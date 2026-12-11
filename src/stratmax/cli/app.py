"""`stratmax` command. Every command calls one service function; `--json` prints the raw result."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any

import typer

from stratmax import services
from stratmax.ingest.pipeline import ScopeTag
from stratmax.ingest.unpack import default_rar_tool
from stratmax.settings import ConfigError, load_settings
from stratmax.storage import catalog
from stratmax.storage.lock import DatabaseBusy

# Run without a command, `stratmax` shows an overview and exits normally (it used to print help with exit code 2).
app = typer.Typer(add_completion=False, help="StratMax: CS2 demo analysis.")
demos_app = typer.Typer(no_args_is_help=True, help="List and inspect stored matches.")
scope_app = typer.Typer(no_args_is_help=True, help="Tag matches with scopes (my_team, opponent, ...).")
mtype_app = typer.Typer(no_args_is_help=True, help="Set a match's type (official, scrim, pug, practice, trial).")
app.add_typer(demos_app, name="demos")
app.add_typer(scope_app, name="scope")
app.add_typer(mtype_app, name="match-type")

JsonOpt = Annotated[bool, typer.Option("--json", help="Print the result as JSON.")]


def _app() -> services.App:
    try:
        settings = load_settings()
    except ConfigError as exc:
        typer.echo(f"Config problem: {exc}", err=True)
        raise typer.Exit(2) from exc
    _setup_logging(settings.data_dir / "logs", settings.log_level)
    return services.App(settings)


def _setup_logging(folder: Path, level: str) -> None:
    root = logging.getLogger("stratmax")
    if root.handlers:
        return
    folder.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(folder / "stratmax.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    root.setLevel(level)


def _out(data: Any, as_json: bool, text: str | None = None) -> None:
    if as_json or text is None:
        typer.echo(json.dumps(data, indent=2, default=str, ensure_ascii=False))
    else:
        typer.echo(text)


def _parse_scopes(values: list[str] | None) -> list[ScopeTag]:
    out = []
    for v in values or []:
        scope, _, preset = v.partition(":")
        try:
            out.append(ScopeTag(scope, preset))
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    return out


def _report_text(reports: list[dict[str, Any]]) -> str:
    lines = []
    for r in reports:
        lines.append(f"{r['source']}:")
        lines.extend(f"  note: {n}" for n in r.get("notes", []))
        if r["error"]:
            lines.append(f"  refused: {r['error']}")
        for f in r["files"]:
            lines.append(f"  {f['name']}: {f['status']} ({f['match_id'] or '-'}, {f['seconds']:.0f} s)")
            if f["message"]:
                lines.append(f"    {f['message']}")
            lines.extend(f"    warning: {w}" for w in f["warnings"])
            lines.extend(f"    want-list: {w}" for w in f.get("want_list", []))
            lines.extend(f"    tag: {w}" for w in f.get("tags", []))
        if r["skipped"]:
            lines.append(f"  skipped (not demos): {', '.join(r['skipped'])}")
    return "\n".join(lines)


@app.command()
def ingest(
    paths: Annotated[list[Path], typer.Argument(help="Demo files or archives (.dem, .gz, .zst, .zip, .rar, .7z...).")],
    scope: Annotated[
        list[str] | None,
        typer.Option(help="Scope to tag the match with; repeatable. Use benchmark:<preset> for a benchmark preset."),
    ] = None,
    match_type: Annotated[str | None, typer.Option(help="official, scrim, pug, practice or trial.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Ingest demo files or archives into StratMax's storage; each file is removed once every demo in it is stored."""
    a = _app()
    try:
        reports = services.ingest_paths(a, paths, _parse_scopes(scope), match_type, remove_originals=True)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(reports, as_json, _report_text(reports))
    if not all(r["ok"] for r in reports):
        raise typer.Exit(1)


def _not_preset_text(folder: str) -> str:
    return f"  skipped folder {folder}: its name is not a preset id (see `stratmax presets`), so its demos wait there"


@app.command("ingest-inbox")
def ingest_inbox(as_json: JsonOpt = False) -> None:
    """Look in the inbox folder(s) once and ingest every new, fully downloaded file."""
    a = _app()
    res = services.ingest_inbox(a)
    text = [f"inbox: {', '.join(res['folders']) or '(no folder found)'}"]
    text += [f"  missing folder: {m}" for m in res["missing_folders"]]
    text += [f"  still downloading (will retry): {w}" for w in res["waiting"]]
    text += [_not_preset_text(x) for x in res["not_preset_folders"]]
    text.append(_report_text(res["ingested"]) or "  nothing new")
    _out(res, as_json, "\n".join(text))


@app.command()
def watch() -> None:
    """Keep polling the inbox and ingest new files as they finish downloading (Ctrl+C to stop)."""
    from stratmax.ingest.inbox import Inbox

    a = _app()
    typer.echo(
        f"Watching {', '.join(str(p) for p in a.settings.inbox.paths)} every "
        f"{a.settings.inbox.poll_seconds} s. Press Ctrl+C to stop."
    )

    def show(rep) -> None:
        res = services.core.inbox_result(a, rep)
        for x in res["not_preset_folders"]:
            if x not in warned:
                warned.add(x)
                typer.echo(_not_preset_text(x))
        if res["ingested"]:
            typer.echo(_report_text(res["ingested"]))

    warned: set[str] = set()

    try:
        Inbox(a.ingestor).watch(on_report=show)
    except KeyboardInterrupt:
        typer.echo("Stopped.")


@app.command()
def reingest(
    matches: Annotated[list[str] | None, typer.Argument(help="Match ids; default: every outdated match.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Re-parse matches from their stored originals (needed after an ingest schema upgrade)."""
    a = _app()
    res = services.reingest(a, matches)
    lines = [f"{r['name']}: {r['status']} {r['message']}" for r in res] or ["Nothing to re-ingest."]
    _out(res, as_json, "\n".join(lines))


@app.command("add-loadouts")
def add_loadouts_cmd(as_json: JsonOpt = False) -> None:
    """Add loadouts (what each player carries) to matches stored before they were kept, for the review page."""
    a = _app()
    res = services.add_loadouts(a)
    lines = [f"{r['name']}: {r['status']} {r['message']}" for r in res] or ["Every match already has loadouts."]
    _out(res, as_json, "\n".join(lines))


prospects_app = typer.Typer(no_args_is_help=True, help="Watchlist: players you are considering (Phase 7).")
app.add_typer(prospects_app, name="prospects")


@prospects_app.command("add")
def prospects_add(
    player: Annotated[str, typer.Argument(help="Player name as in the demos, or steamid64")],
    reason: Annotated[str | None, typer.Option(help="Why (gameplay only)")] = None,
    role: Annotated[str | None, typer.Option(help="entry, second, support, awp, lurker, anchor, rotator, igl")] = None,
    slot: Annotated[str | None, typer.Option(help='Slot considered, e.g. "B anchor on Inferno"')] = None,
    as_json: JsonOpt = False,
) -> None:
    """Put a player on the watchlist, or update the reason, role or slot."""
    from stratmax.services import prospects as P

    res = _analysis_call(P.add_prospect, _app(), player, reason, role, slot)
    s = res["seen_in"]
    who = res["player"]["name"] or res["player"]["steamid"]
    _out(res, as_json, f"{who}: {res['action']} (seen in {s['matches']} stored match(es), {s['rounds']} rounds)")


@prospects_app.command("remove")
def prospects_remove(player: str, as_json: JsonOpt = False) -> None:
    """Take a player off the watchlist."""
    from stratmax.services import prospects as P

    res = _analysis_call(P.remove_prospect, _app(), player)
    who = res["player"]["name"] or res["player"]["steamid"]
    text = f"{who}: " + ("removed from the watchlist" if res["removed"] else "was not on the watchlist")
    _out(res, as_json, "\n".join([text, *(f"  note: {n}" for n in res["notes"])]))


@prospects_app.command("list")
def prospects_list(as_json: JsonOpt = False) -> None:
    """The watchlist and the stored matches each player appears in."""
    from stratmax.services import prospects as P

    res = _analysis_call(P.list_prospects, _app())
    words = {"with_us": "with us", "against_us": "against us", "elsewhere": "elsewhere", "benchmark": "benchmark demos"}
    lines = [f"{len(res['prospects'])} player(s) on the watchlist"]
    for p in res["prospects"]:
        want = ", ".join(x for x in (p["role"], p["slot"]) if x)
        lines.append(f"  {p['player']['name'] or '?'} ({p['player']['steamid']})" + (f"  for: {want}" if want else ""))
        if p["reason"]:
            lines.append(f"    reason: {p['reason']}")
        ctx = ", ".join(f"{words[c]} {v['matches']} ({v['rounds']} rounds)" for c, v in p["by_context"].items())
        lines.append(f"    {p['matches']} match(es), {p['rounds']} rounds ({p['confidence']}): {ctx or 'not seen yet'}")
        lines += [f"    {m['match_id']}  {m['map']:<11} {m['result']}  ({words[m['context']]})" for m in p["latest"]]
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


def _fit_text(res: dict) -> str:
    def rng(v: dict) -> str:
        if v["player"] is None:
            return "-"
        return (
            f"{v['player']:g} (others {v['lineup_low']:g} to {v['lineup_high']:g})"
            if v["lineup_low"] is not None
            else f"{v['player']:g}"
        )

    s, who = res["sample"], res["player"]["name"] or res["player"]["steamid"]
    lines = [
        f"{who}: fit report" + (f", replacing {res['replacing']}" if res["replacing"] else ""),
        f"  {s['rounds']} rounds in {s['matches']} match(es) - confidence: {s['confidence']}",
        f"  lineup: {', '.join(res['lineup'])}",
    ]
    heads = {
        "points_for": "Points for",
        "points_against": "Points against",
        "different_from_lineup": "Different from your lineup",
        "open_questions": "Open questions",
    }
    for k, title in heads.items():
        lines.append(f"{title}:")
        lines += [f"  - {x}" for x in res["summary"][k]] or ["  (nothing with enough rounds behind it)"]
    lines.append("Role (provisional):")
    for side, r in res["role_fit"]["player"].items():
        got = "; ".join(f"{x['role']} ({x['because']})" for x in r["labels"]) or "no clear role"
        lines.append(f"  {side}: {got}  (n={r['evidence']['rounds']}, {r['confidence']})")
    for side, miss in res["role_fit"]["not_shown_by_lineup"].items():
        lines.append(f"  {side}, not shown by your lineup: {', '.join(miss) or 'nothing'}")
    lines.append("Maps:")
    for m in res["map_pool"]:
        rating = "" if m["sm_rating"] is None else f", SM rating {m['sm_rating']:.2f}, ADR {m['adr']:.0f}"
        lines.append(f"  {m['map']:<11} {m['rounds']:>3} rounds ({m['confidence']}){rating}")
    lines.append("Same setup spots as your players (30 % or more):")
    ov = [o for o in res["positions"]["overlaps"] if o["overlap"] >= 0.3]
    lines += [
        f"  {o['map']} {o['side']} with {o['with']}{' (replaced)' if o['replaced'] else ''}: {o['overlap']:.0%}"
        f" (n={o['n']} and {o['n_other']}, {o['confidence']}) {', '.join(o['shared_zones'])}"
        for o in ov
    ] or ["  none"]
    lines.append("Tempo (medians):")
    for side, t in res["tempo"].items():
        lines.append(
            f"  {side}: first contact {rng(t['first_contact_s'])} s; first flash {rng(t['first_flash_s'])} s "
            f"(n={t['n']}, {t['confidence']})"
        )
    u, e = res["utility"], res["economy"]
    lines.append(f"Utility per round (n={u['n']}, {u['confidence']}):")
    lines.append("  " + "; ".join(f"{k} {rng(v)}" for k, v in u["thrown_per_round"].items()))
    lines.append(f"  damage {rng(u['utility_damage_per_round'])}; flash assists {rng(u['flash_assists_per_round'])}")
    d = e["drops"]
    lines.append("Economy:")
    lines.append(
        f"  drops per 100 rounds: given {rng(d['drops_given_per_100_rounds'])}, received "
        f"{rng(d['drops_received_per_100_rounds'])} (n={d['n']}, {d['confidence']})"
    )
    w = e["rounds_when_team_saved"]
    lines.append(
        f"  well armed in team saves: {rng(e['well_armed_in_team_saves'])} (share; n={w['n']}, {w['confidence']})"
    )
    lines.append("Pressure:")
    p = res["pressure"]
    lines += [f"  {p['missing']}"] if "missing" in p else [f"  - {x}" for x in p["observations"]] or ["  no difference"]
    c = res["consistency"]
    if c["matches"]:
        lines.append(
            f"Consistency: SM rating {c['lowest']} to {c['highest']} (median {c['median']}), {c['matches']} match(es)"
        )
    lines.append("Level:")
    lines += [f"  {x['level']}: {x['rounds']} rounds" for x in res["level"]["where_the_rounds_come_from"]]
    g = res["level"]["grades"]
    if "missing" in g:
        lines.append(f"  grades: {g['missing']}")
    for k in g.get("kpis", []):
        t = k.get("target_division")
        if t and t.get("grade") is not None:
            thin = ", thin" if t.get("thin") else ""
            lines.append(
                f"  {k['kpi']:<24} {k['value']}  grade {t['grade']:.0f} against the target division (n={k['n']}{thin})"
            )
    if res["replacement"]:
        lines.append(f"Next to {res['replacement']['replaced']} on the same maps and sides:")
        for r in res["replacement"]["same_maps_and_sides"]:
            x = r["kpis"]
            lines.append(
                f"  {r['map']} {r['side']}: SM rating {x['sm_rating']['player']} / {x['sm_rating']['replaced']}, ADR "
                f"{x['adr']['player']} / {x['adr']['replaced']} (n={r['n']} and {r['n_replaced']}, {r['confidence']})"
            )
    sh = res["shared_history"]["sample"]
    lines.append(
        f"Shared history: {sh['rounds']} rounds together ({sh['confidence']}); details: stratmax prospects shared"
    )
    lines.append("Demos can't show:")
    lines += [f"  - {x}" for x in res["cannot_be_seen_in_demos"]]
    lines.append("Trial plan:")
    lines += [f"  {i}. {x}" for i, x in enumerate(res["trial_plan"], start=1)]
    lines += [f"  note: {n}" for n in res["notes"]]
    return "\n".join(lines)


ReplacingOpt = Annotated[str | None, typer.Option(help="Current player they would replace")]


@prospects_app.command("fit")
def prospects_fit(
    player: str, replacing: ReplacingOpt = None, map_name: MapOpt = None, as_json: JsonOpt = False
) -> None:
    """Fit report for a watched player: every part with n and confidence, no overall score."""
    from stratmax.services import fit

    res = _analysis_call(fit.fit_report, _app(), player, replacing, map_name)
    _out(res, as_json, _fit_text(res))


def _trial_text(res: dict) -> str:
    def team(b: dict | None) -> str:
        if not b:
            return "no rounds"
        w, o = b["round_wins"], b["opening_duels"]
        return (
            f"won {w['win_pct']}% of {w['n']} rounds ({w['confidence']}), opening duels {o['win_pct']}% of {o['n']}, "
            f"deaths traded {b['deaths_traded_pct']}%"
        )

    s, who = res["sample"], res["player"]["name"] or res["player"]["steamid"]
    lines = [
        f"{who}: trial report",
        f"  {s['rounds']} rounds in {s['matches']} trial match(es) - confidence: {s['confidence']}",
    ]
    lines += [f"    {m['match_id']}  {m['map']:<11} {m['match_type']:<9} {m['result']}" for m in res["trial_matches"]]
    t = res["team"]
    lines += ["Your team (same maps):", f"  with {who}: {team(t['overall']['trial'])}"]
    lines.append(f"  usual lineup: {team(t['overall']['usual'])}")
    for r in t["by_map_and_side"]:
        lines.append(f"  {r['map']} {r['side']}: with {team(r['trial'])}")
        lines.append(f"  {'':<{len(r['map']) + len(r['side']) + 2}} usual {team(r['usual'])}")
    lines.append("Differences large enough to write down:")
    lines += [f"  - {x}" for x in t["observations"]] or ["  none"]
    lines.append("Your players, in the trial / with the usual lineup:")
    for p in res["your_players"]:
        lines.append(
            f"  {p['player']:<14} SM rating {p['sm_rating']['trial']} / {p['sm_rating']['usual']}, ADR "
            f"{p['adr']['trial']} / {p['adr']['usual']} (n={p['n_trial']} and {p['n_usual']}, {p['confidence']})"
        )
    lines.append("What the fit report expected:")
    e = res["fit_report_check"]
    if "missing" in e:
        lines.append(f"  {e['missing']}")
    else:
        lines.append(f"  from {e['rounds_before']} other rounds ({e['confidence_before']})")
        for r in e["roles"]:
            exp, seen = (", ".join(r[k] or []) or "no clear role" for k in ("expected", "seen"))
            lines.append(
                f"  {r['what']}: expected {exp}, seen {seen}: {r['reading']} (n={r['n_before']} and {r['n_trial']})"
            )
        for r in e["numbers"]:
            lines.append(
                f"  {r['what']}: {r['before']:g} before, {r['trial']:g} in the trial: {r['reading']} "
                f"(n={r['n_before']} and {r['n_trial']})"
            )
        for r in e["conflicts"]:
            seen = "-" if r["seen"] is None else f"{r['seen']:.0%}"
            lines.append(f"  {r['what']}: expected {r['expected']:.0%}, seen {seen}: {r['reading']}")
    lines.append("Still open:")
    lines += [f"  {i}. {x}" for i, x in enumerate(res["still_open"], start=1)]
    lines.append("Demos can't show: " + "; ".join(res["cannot_be_seen_in_demos"]))
    lines += [f"  note: {n}" for n in res["notes"]]
    return "\n".join(lines)


@prospects_app.command("trial")
def prospects_trial(
    player: str, replacing: ReplacingOpt = None, map_name: MapOpt = None, as_json: JsonOpt = False
) -> None:
    """Trial report: matches marked trial against your usual lineup, and against what the fit report expected."""
    from stratmax.services import trials

    res = _analysis_call(trials.trial_report, _app(), player, replacing, map_name)
    _out(res, as_json, _trial_text(res))


@prospects_app.command("evaluate")
def prospects_evaluate(
    player: str,
    demos: Annotated[list[str], typer.Argument(help="Demo files, archives or folders of this player")],
    replacing: ReplacingOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Store demos of a watched player (tagged prospect), then show the fit report."""
    from stratmax.services import fit

    res = _analysis_call(fit.evaluate_player, _app(), player, list(demos), replacing)
    head = []
    for r in res.get("stored_demos", []):
        head.append(
            f"{r['source']}: " + (r["error"] or ", ".join(f"{x['status']} {x['match_id']}" for x in r["files"]))
        )
    _out(res, as_json, "\n".join([*head, _fit_text(res)]))


@prospects_app.command("shared")
def prospects_shared(player: str, map_name: MapOpt = None, as_json: JsonOpt = False) -> None:
    """How a player and your current players played together, from rounds on the same team."""
    from stratmax.services import prospects as P

    res = _analysis_call(P.shared_history, _app(), player, map_name)
    s = res["sample"]

    def rate(r: dict) -> str:
        return "-" if r["share"] is None else f"{r['share']:.0%} ({r['count']} of {r['n']}, {r['confidence']})"

    lines = [
        f"{res['player']['name'] or res['player']['steamid']}: shared history with your current players",
        f"  {s['rounds']} rounds in {s['matches']} match(es) - confidence: {s['confidence']}",
    ]
    for t in res["teammates"]:
        mate, tr, fa, tf = t["teammate"]["name"], t["trades"], t["flash_assists"], t["team_flashes"]
        lines.append(f"  with {mate}: {t['rounds_together']} rounds, won {rate(t['round_wins']['all'])}")
        lines.append(
            f"    traded {mate}: {rate(tr['player_traded_mate'])}; was traded by: {rate(tr['mate_traded_player'])}"
        )
        lines.append(
            f"    flash assists for / from {mate}: {fa['player_for_mate']} / {fa['mate_for_player']}; "
            f"blinded / was blinded by: {tf['player_blinded_mate']} / {tf['mate_blinded_player']}"
        )
        if t["spacing"]:
            lines.append(
                f"    median distance {t['spacing']['median_distance']} units, within trade range "
                f"{t['spacing']['share_of_time_within_trade_range']:.0%} of the time"
            )
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


review_app = typer.Typer(no_args_is_help=True, help="The review page in your browser (Phase 9).")
app.add_typer(review_app, name="review")


@review_app.command("serve")
def review_serve(
    port: Annotated[int, typer.Option(help="Port on 127.0.0.1")] = 8765,
    no_open: Annotated[bool, typer.Option("--no-open", help="Don't open the browser")] = False,
) -> None:
    """Open the review page (replays, heatmaps, round overlay, map editor) at http://127.0.0.1:PORT; Ctrl+C stops."""
    from stratmax.review.server import serve

    typer.echo(f"Review page at http://127.0.0.1:{port}/  (only this computer can open it; Ctrl+C to stop)")
    with contextlib.suppress(KeyboardInterrupt):
        serve(_app(), port, open_browser=not no_open)
    typer.echo("Review page stopped.")


app_app = typer.Typer(invoke_without_command=True, help="StratMax as an app in your browser (Phase 12, D-108).")
app.add_typer(app_app, name="app")


@app_app.callback()
def app_start(
    ctx: typer.Context,
    no_open: Annotated[bool, typer.Option("--no-open", help="Don't open the browser")] = False,
) -> None:
    """Start StratMax and open it in your browser; it stops by itself a few seconds after the last StratMax tab is
    closed. Started again while it runs, it only opens a new tab. The StratMax shortcut runs this without a console."""
    if ctx.invoked_subcommand:
        return
    from stratmax.review.server import serve_app

    a = _app()
    logging.getLogger("uvicorn.error").handlers = logging.getLogger("stratmax").handlers
    with contextlib.suppress(KeyboardInterrupt):
        typer.echo(serve_app(a, open_browser=not no_open))


@app_app.command("shortcut")
def app_shortcut(
    desktop: Annotated[bool, typer.Option("--desktop/--no-desktop", help="Also put one on the desktop")] = True,
) -> None:
    """Make the StratMax shortcut in the Start menu (and on the desktop): one click starts StratMax in your browser,
    without a console window."""
    from stratmax.services.shortcuts import make_shortcuts

    for path in make_shortcuts(_app().settings.project_root, desktop):
        typer.echo(f"made {path}")


faceit_app = typer.Typer(no_args_is_help=True, help="FACEIT: connection status and a live check (Phase 6).")
app.add_typer(faceit_app, name="faceit")


@faceit_app.command("status")
def faceit_status(as_json: JsonOpt = False) -> None:
    """Is a FACEIT key set, and how many stored demos carry a FACEIT match id (does not go online)."""
    from stratmax.services import faceit

    res = faceit.status(_app())
    lines = [
        f"FACEIT API key: {'set' if res['api_key_set'] else 'not set'}",
        f"Downloads token: {'set' if res['downloads_token_set'] else 'not set'}",
        f"Stored matches with a FACEIT match id in the file name: {res['with_faceit_id']} of {res['matches']}",
    ]
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@faceit_app.command("check")
def faceit_check(
    match: Annotated[str | None, typer.Argument(help="Match id; default: the first one with a FACEIT id")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Look one stored match up at FACEIT (one request with your key) and compare its players; stores nothing."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit

    try:
        res = faceit.check(_app(), match)
    except (FaceitError, services.core.NotFound) as exc:
        raise typer.BadParameter(str(exc)) from exc
    d, f = res["demo"], res["faceit"]
    verdict = "the same match" if res["same_match"] else "NOT clearly the same match"
    lines = [
        f"{res['match_id']} = FACEIT {res['faceit_match_id']}: {verdict} ({res['shared_players']} players shared)",
        f"  demo:   {d['teams'][0]} vs {d['teams'][1]} on {d['map']}",
        f"  FACEIT: {' vs '.join(f['teams']) or '-'}, {f['competition'] or '-'} ({f['region'] or '-'})",
        f"  played: {f['started_at'] or '-'} UTC; demo link: {'yes' if f['has_demo_url'] else 'no'}",
    ]
    if res["rate_limit_headers"]:
        lines.append("  limits: " + ", ".join(f"{k}={v}" for k, v in res["rate_limit_headers"].items()))
    _out(res, as_json, "\n".join(lines))


def sync_lines(res: dict) -> list[str]:
    lines = [
        f"Stored matches with a FACEIT id: {res['with_faceit_id']}; linked now: {len(res['linked'])}"
        + (f", linked before: {res['already_linked']}" if res["already_linked"] else "")
    ]
    lines += [
        f"  {m['match_id']}: {' vs '.join(t or '?' for t in m['teams'])}, {m['played_at'] or '-'} UTC, "
        f"{m['competition'] or '-'}"
        for m in res["linked"]
    ]
    lines += [f"  not linked {m['match_id']}: {m['why']}" for m in res["not_linked"]]
    lines += [f"  match type set: {m['match_id']} -> {m['match_type']}" for m in res["type_set"]]
    lines += [
        f"  your type kept: {m['match_id']} is {m['yours']}, FACEIT says {m['faceit']}" for m in res["type_differs"]
    ]
    if res.get("problem"):
        lines.append(f"  stopped: {res['problem']}")
    h = res.get("found_by_history")
    if h:
        lines.append(
            f"Your team's demos without a FACEIT id: {h.get('looked_for', 0)}; found in your players' FACEIT history: "
            f"{len(h['linked'])}"
        )
        lines += [
            f"  {m['match_id']}: {' vs '.join(t or '?' for t in m['teams'])}, {m['played_at'] or '-'} UTC, "
            f"{m['competition'] or '-'}"
            for m in h["linked"]
        ]
        lines += [
            f"  not found {m['match_id']} ({' vs '.join(t or '?' for t in m['teams'])}): {m['why']}"
            for m in h.get("not_found", [])
        ]
        lines += [f"  match type set: {m['match_id']} -> {m['match_type']}" for m in h.get("type_set", [])]
        lines += [
            f"  your type kept: {m['match_id']} is {m['yours']}, FACEIT says {m['faceit']}"
            for m in h.get("type_differs", [])
        ]
        if h.get("problem"):
            lines.append(f"  stopped: {h['problem']}")
    return lines


@faceit_app.command("sync")
def faceit_sync(
    refresh: Annotated[bool, typer.Option("--refresh", help="Look up matches that are linked already, too.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Real date, competition and (when unknown) match type from FACEIT for stored demos with a FACEIT id (D-121)."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit

    try:
        res = faceit.sync(_app(), refresh)
    except FaceitError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, "\n".join(sync_lines(res)))


@faceit_app.command("next")
def faceit_next(
    link: Annotated[str | None, typer.Argument(help="A FACEIT match room (or championship) link to add")] = None,
    remove: Annotated[str | None, typer.Option("--remove", help="Forget a pasted match or championship id")] = None,
    as_json: JsonOpt = False,
) -> None:
    """My team's next FACEIT league match: watched leagues plus pasted match room links (D-124)."""
    from datetime import datetime

    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit_next as FN

    a = _app()
    try:
        if remove:
            FN.remove_link(a, remove)
        res = FN.add_link(a, link) if link else FN.next_matches(a)
    except (FaceitError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    lines = []
    for m in res["matches"]:
        ts = m["scheduled_ts"]
        when = datetime.fromtimestamp(ts).strftime("%a %b %d %H:%M") if ts else "no time yet"
        lines.append(f"{when}  vs {m['opponent']['name'] or '?'}  {m['competition'] or ''}  ({m['source']})")
    lines = lines or ["No scheduled league match of your team found on FACEIT."]
    _out(res, as_json, "\n".join(lines + [f"- {n}" for n in res["notes"]]))


@faceit_app.command("demos")
def faceit_demos_cmd(
    show_all: Annotated[bool, typer.Option("--all", help="List stored matches too, not only missing ones")] = False,
    refresh: Annotated[bool, typer.Option("--refresh", help="Ask FACEIT again instead of the kept copy")] = False,
    as_json: JsonOpt = False,
) -> None:
    """My team's FACEIT league matches of the last year without a stored demo, with match room links (D-125)."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit_demos

    try:
        res = faceit_demos.my_league_matches(_app(), only_missing=not show_all, refresh=refresh)
    except FaceitError as exc:
        raise typer.BadParameter(str(exc)) from exc
    lines = [
        f"{m['date'] or '?'}  vs {m['against'] or '?'}  {m['result'] or ''} {m['score'] or ''}  [{m['demo']}]"
        f"  {m['match_room'] or ''}"
        for m in res["matches"]
    ]
    counts = ", ".join(f"{k}: {v}" for k, v in sorted(res["counts"].items()))
    extra = [f"- {n}" for n in res["notes"] + res.get("problems", [])]
    _out(res, as_json, "\n".join([*lines, f"Counts: {counts}", *extra]))


economy_app = typer.Typer(no_args_is_help=True, help="Economy: money checks, buy types and the buy-type review.")
app.add_typer(economy_app, name="economy")


@economy_app.command("recheck")
def economy_recheck(
    matches: Annotated[list[str] | None, typer.Argument(help="Match ids; default: every stored match.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Check every money change of stored matches against config/economy_defaults.yaml (no re-ingest)."""
    from stratmax.services import economy

    res = economy.recheck(_app(), matches)
    lines = []
    for r in res:
        lines.append(
            f"{r['match_id']}  rules {r['ruleset_id']}: {r['passed']}/{r['checks']} checks passed, "
            f"{r['rounds'] - len(r['rounds_not_explained'])}/{r['rounds']} rounds fully explained"
        )
        for o in r["overrides"]:
            lines.append(f"    demo sets {o['key']} = {o['demo']} (default {o['default']}, {o['convar']})")
        for f in r["failures"]:
            lines.append(
                f"    round {f['round']} team {f['team']} {f['check']}: expected {f['expected']}, "
                f"observed {f['observed']} ({f['detail']})"
            )
    _out(res, as_json, "\n".join(lines) or "No stored matches.")


@economy_app.command("buys")
def economy_buys(
    match: Annotated[str, typer.Argument(help="Match id (the first few characters are enough).")],
    export: Annotated[bool, typer.Option("--export", help="Also write a CSV to review in Excel.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Both teams' buy type in every round of a match, with the money behind it (to check the classification)."""
    from stratmax.services import economy

    a = _app()
    try:
        res = economy.buy_review(a, match, export)
    except services.core.NotFound as exc:
        raise typer.BadParameter(str(exc)) from exc
    teams = res["teams"]
    lines = [
        f"{res['match_id']}  {res['map']}  "
        + "  vs  ".join(f"{t['name'] or k}{' (your team)' if t['my_team'] else ''}" for k, t in sorted(teams.items())),
        "  per player: equip = equipment after the buy, spent, left = money kept; bought/saved = players; "
        "* = mixed buy; ! = money not fully explained",
        f"  {'rnd':>3} {'score':>5}  {'team':<24} {'side':<3} {'buy type':<9} {'equip':>6} {'spent':>6} "
        f"{'left':>6} {'b/s':>4}  {'loss bonus':>10}  {'vs':<9} result",
    ]
    for r in res["rows"]:
        lines.append(
            f"  {r['round']:>3} {r['score']:>5}  {r['team'][:24]:<24} {r['side']:<3} {r['buy_type']:<9} "
            f"{r['equipment_per_player']:>6} {r['spent_per_player']:>6} {r['left_per_player']:>6} "
            f"{r['players_bought']}/{r['players_saved']:<2}{'*' if r['mixed_buy'] else ' '} "
            f"{r['loss_bonus_if_lost'] or '':>10}  {r['opponent_buy_type'] or '?':<9} "
            f"{'won' if r['won'] else 'lost'}{' !' if not r['money_explained'] else ''}"
        )
    lines.append("  " + ", ".join(f"{k} {v}" for k, v in res["counts"]))
    if res.get("exported_to"):
        lines += [f"  Written to {res['exported_to']}", f"  {res['how_to_review']}"]
    _out(res, as_json, "\n".join(lines))


@economy_app.command("decisions")
def economy_decisions(
    team: Annotated[str, typer.Argument(help='Team name as in the demos, or "my team".')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """How save/buy decisions turned out: wins per opponent buy, next round's money vs the other choice, failed buys."""
    from stratmax.services import economy

    res = _analysis_call(economy.buy_decisions, _app(), team, _query(map_name, side, None, match_type, None, scope))
    lines = [f"Buy decisions: {res['team']}", *_header(res)]
    words = {"after_pistol_loss": "after a lost pistol round", "short_money": "short of a full buy", "bonus": "bonus"}
    for d in res["decisions"]:
        title = words.get(d["decision"], d["decision"])
        if d.get("loss_level"):
            title += f", loss bonus level {d['loss_level']}"
        lines.append(f"  {title} ({d['rounds']} rounds)")
        for choice, c in d["choices"].items():
            opp = ", ".join(f"vs {o} {v['won']}/{v['rounds']}" for o, v in sorted(c["by_opponent_buy"].items()))
            alt = c["other_choice_next_money_if_lost"]
            lines.append(
                f"    {choice:<5} won {c['won']}/{c['rounds']} ({c['confidence']}); {opp}; next round full buy "
                f"{c['next_round_full_buy_pct']} %, money {c['next_round_money_avg']}"
                + (f" (other choice, if lost: {alt})" if alt is not None else "")
                + f"; their gear destroyed {c['opponent_gear_destroyed_avg']}"
            )
        if d.get("observation"):
            lines.append(f"    -> {d['observation']}")
    fb = res["failed_buys"]
    lines.append(
        f"  failed buys: {fb['rounds']} (" + ", ".join(f"{k} {v}" for k, v in sorted(fb["by_kind"].items())) + ")"
    )
    ap = res["after_plant_CT"]
    if "missing" not in ap:
        lines.append(
            "  after a plant (CT): "
            + "; ".join(
                f"{k} {v['won']}/{v['rounds']} won, kept {v['equipment_kept_per_round']} of gear, next full buy "
                f"{v['next_round_full_buy_pct']} %"
                for k, v in sorted(ap.items())
            )
        )
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@economy_app.command("report")
def economy_report_cmd(
    team: Annotated[str, typer.Argument(help='Team name as in the demos, or "my team".')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A team's economy: win rate per buy type and matchup, decisions, failed buys, money checks."""
    from stratmax.services import economy

    res = _analysis_call(economy.economy_report, _app(), team, _query(map_name, side, None, match_type, None, scope))
    lines = [f"Economy: {res['team']}", *_header(res), "  by buy type:"]
    for bt, v in res["by_buy_type"].items():
        lines.append(
            f"    {bt:<9} won {v['won']}/{v['rounds']} ({v['win_pct']} %, {v['confidence']}), "
            f"money {v['money_per_player']}, equipment {v['equipment_per_player']} per player"
        )
    lines.append(
        "  most common matchups: "
        + ", ".join(f"{k} {v['won']}/{v['rounds']}" for k, v in list(res["matchups"].items())[:6])
    )
    fb = res["failed_buys"]
    lines.append(
        f"  failed buys: {fb['rounds']} (" + ", ".join(f"{k} {v}" for k, v in sorted(fb["by_kind"].items())) + ")"
    )
    mc = res["money_checks"]
    lines.append(f"  money checks: {mc['passed']}/{mc['checks']} passed")
    lines.append("  decisions in detail: stratmax economy decisions; habits: stratmax economy habits")
    _out(res, as_json, "\n".join(lines))


@economy_app.command("player")
def economy_player(
    player: Annotated[str, typer.Argument(help="Player name or steamid.")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Which loadouts pay off for a player, in low-money rounds and in full buys."""
    from stratmax.services import economy

    res = _analysis_call(
        economy.buy_effectiveness, _app(), player, _query(map_name, side, round_type, None, None, scope)
    )
    lines = [f"Buys: {res['player']['name']}", *_header(res)]
    for eco, b in res["by_economy"].items():
        a = b["all"]
        lines.append(
            f"  {eco} economy: {a['rounds']} rounds, {a['kills_per_round']} kills and {a['damage_per_round']} damage "
            f"per round, survived {a['survival_pct']} %, {a['damage_per_1000']} damage per $1,000"
        )
        for ld in b["loadouts"][:8]:
            lines.append(
                f"    {ld['loadout']:<28} {ld['rounds']:>3} rounds  {ld['damage_per_round']:>6} dmg  "
                f"{ld['kills_per_round']:>4} kpr  open {ld['opening_duels']['won']}-{ld['opening_duels']['lost']}  "
                f"won {ld['round_win_pct']} %  ({ld['confidence']})"
            )
        if b["best_loadout"]:
            lines.append(
                f"    best: {b['best_loadout']}"
                + (f"; worst: {b['worst_loadout']}" if b["worst_loadout"] else "")
                + f" ({b['ranked_on']})"
            )
    lines.append(f"  weapons received from teammates: {res['weapons_received']}")
    _out(res, as_json, "\n".join(lines))


@economy_app.command("habits")
def economy_habits(
    team: Annotated[str, typer.Argument(help='Team name as in the demos, or "my team".')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A team's economy habits: force vs save by money, favourite forces, save quality, drops, after pistols."""
    from stratmax.services import economy

    res = _analysis_call(
        economy.team_economy_habits, _app(), team, _query(map_name, side, None, match_type, None, scope)
    )
    lines = [f"Economy habits: {res['team']}", *_header(res)]
    fs = res["force_vs_save_by_money"]
    if "missing" in fs:
        lines.append(f"  force vs save: {fs['missing']}")
    else:
        lines.append("  short of a full buy, by money per player:")
        lines += [f"    {k}: bought {v['buy']}, saved {v['save']} ({v['confidence']})" for k, v in fs.items()]
    lines.append(
        "  favourite force buys: "
        + (", ".join(f"{f['primary']} {f['times']}" for f in res["favourite_force_buys"]) or "-")
    )
    sq = res["save_quality"]
    lines.append(
        f"  saves: {sq['money_kept_per_player_in_ecos']} kept per player in {sq['eco_rounds']} eco rounds; "
        f"{sq['equipment_kept_per_lost_buy_round']} of gear kept per lost buy round ({sq['lost_buy_rounds']})"
    )
    dr = res["drops"]
    lines.append(f"  drops: {dr['total']} in {dr.get('rounds_with_a_drop', 0)} rounds")
    lines += [f"    {p['giver']} -> {p['receiver']}: {p['times']} ({', '.join(p['items'])})" for p in dr["pairs"][:6]]
    ap = res["after_pistol_rounds"]
    if "missing" not in ap:
        for k, v in ap.items():
            lines.append(
                f"  after they {k}: "
                + ", ".join(f"{b} {n}" for b, n in v["choices"].items())
                + f"; won {v['won']}/{v['rounds']}; next round "
                + ", ".join(f"{b} {n}" for b, n in v["next_round_buys"].items())
            )
    _out(res, as_json, "\n".join(lines))


@economy_app.command("evaluate")
def economy_evaluate(
    money: Annotated[int, typer.Argument(help="Average money per player at the start of the round.")],
    team: Annotated[str, typer.Option(help='Team name, or "my team".')] = "my team",
    map_name: MapOpt = None,
    loss_level: Annotated[int | None, typer.Option(help="Loss-bonus level 1-5 if this round is lost.")] = None,
    score: Annotated[str | None, typer.Option(help="ahead, behind or close")] = None,
    after_pistol_loss: Annotated[bool, typer.Option(help="The round right after a lost pistol round.")] = False,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """How similar past save/buy decisions turned out, and next round's money after each choice."""
    from stratmax.services import economy

    res = _analysis_call(
        economy.evaluate_buy_decision,
        _app(),
        team,
        map_name,
        money,
        loss_level,
        score,
        after_pistol_loss,
        scope or "default",
    )
    s, nm = res["situation"], res["next_round_money"]
    lines = [
        f"{s['team']}: {s['decision'].replace('_', ' ')} with {s['money_per_player']} per player"
        + (f", loss bonus level {s['loss_level']} ({s['loss_bonus_if_lost']})" if s["loss_level"] else ""),
        f"  next round per player: save and lose {nm['save_and_lose']}, force and lose {nm['force_and_lose']}, "
        f"force and win {nm['force_and_win']} (a full buy needs about {nm['full_buy_needs_per_player']})",
    ]
    for label, key in (("this team", "this_team"), ("every team in scope", "all_teams_in_scope")):
        b = res[key]
        lines.append(f"  {label}: {b['similar_rounds']} similar rounds")
        if b["summary"]:
            for choice, c in b["summary"]["choices"].items():
                lines.append(
                    f"    {choice:<5} won {c['won']}/{c['rounds']}; "
                    f"next round full buy {c['next_round_full_buy_pct']} %"
                )
            if b["summary"].get("observation"):
                lines.append(f"    -> {b['summary']['observation']}")
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@demos_app.command("list")
def demos_list(
    map_name: Annotated[str | None, typer.Option("--map", help="e.g. nuke or de_nuke")] = None,
    scope: Annotated[str | None, typer.Option(help="Only matches with this scope.")] = None,
    match_type: Annotated[str | None, typer.Option(help="Only this match type.")] = None,
    limit: int = 50,
    offset: int = 0,
    as_json: JsonOpt = False,
) -> None:
    """List stored matches, newest first."""
    a = _app()
    res = services.demos_list(a, map_name, scope, match_type, limit, offset)
    lines = [f"{res['total']} match(es)"]
    for m in res["items"]:
        lines.append(
            f"{m['match_id']}  {m['map']:<11} {m['played_at'] or '?':<16}  {m['match_type']:<8} "
            f"{m['team_a'] or 'A'} {m['score_a']}-{m['score_b']} {m['team_b'] or 'B'}  "
            f"scopes={','.join(m['scopes']) or '-'}"
        )
    if res["next_offset"] is not None:
        lines.append(f"... more: --offset {res['next_offset']}")
    _out(res, as_json, "\n".join(lines))


@demos_app.command("show")
def demos_show(match: str, as_json: JsonOpt = False) -> None:
    """Details of one match: teams, players, files, economy checks and stored tables."""
    a = _app()
    try:
        d = services.match_detail(a, match)
    except services.core.NotFound as exc:
        raise typer.BadParameter(str(exc)) from exc
    m = d["match"]
    lines = [
        f"{m['match_id']}  {m['map_name']}  {m['team_a_name']} {m['score_a']}-{m['score_b']} {m['team_b_name']}",
        f"  played {m['played_at']} (from {m['played_at_source']}), type {m['match_type']}, "
        f"{m['rounds_played']} rounds, {m['tick_rate']:.0f} tick, server {m['server_name']!r}",
        f"  scopes: {', '.join(d['scopes']) or '-'}",
        f"  input coverage (share of live ticks with player inputs): {m['input_coverage']:.0%}"
        if m["input_coverage"] is not None
        else "  input coverage: none",
        "  players:",
    ]
    lines += [
        f"    {p['team_key']} {p['name']:<20} rounds={p['rounds']} inputs={p['input_coverage']}" for p in d["players"]
    ]
    er = d.get("economy_rules", {})
    if er.get("ruleset_id"):
        lines.append(
            f"  economy rules: {er['ruleset_id']}"
            + ("".join(f"; demo sets {o['key']} = {o['demo']}" for o in er["demo_overrides"]) or " (defaults)")
        )
    lines.append("  economy checks:")
    lines += [f"    {c['check']}: {c['passed']}/{c['total']}" for c in d["economy_checks"]]
    lines += [
        f"    round {f['round']} team {f['team']}: {f['check']} expected {f['expected']}, saw {f['observed']} "
        f"({f['detail']})"
        for f in d["economy_check_failures"]
    ]
    s = d["spending"]
    lines.append(
        f"  spending: money adds up in {s['money_adds_up']}/{s['player_rounds']} player-rounds; "
        f"{s['with_unnamed_items']} have an item that could not be named"
    )
    lines.append("  files: " + "; ".join(f"{f['name']} ({f['status']})" for f in d["files"]))
    _out(d, as_json, "\n".join(lines))


@scope_app.command("add")
def scope_add(
    matches: Annotated[list[str], typer.Argument(help="One or more match ids (first characters are enough)")],
    scope: Annotated[str, typer.Argument(help="my_team, opponent, prospect, trial or benchmark")],
    preset: Annotated[str, typer.Option(help="Preset id (benchmark scope only), e.g. esea-advanced-na.")] = "",
    as_json: JsonOpt = False,
) -> None:
    """Tag one or more matches with a scope, e.g. `scope add m_1 m_2 benchmark --preset esea-advanced-na`."""
    a = _app()
    try:
        res = services.tag_matches(a, list(matches), scope, preset)
    except (ValueError, services.core.NotFound) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, _tagged_text(res))


def _tagged_text(res: dict) -> str:
    lines = [f"Tagged {res['added']}: {len(res['tagged'])} match(es)"]
    lines += [f"  {m['match_id']}  {m['map']:<12} {m['played_at'] or '':<16}  {m['teams']}" for m in res["tagged"]]
    for m in res["refused_own_team"]:
        lines.append(f"  not tagged {m['match_id']} ({m['teams']}): your own team's matches are never benchmarks")
    return "\n".join(lines)


@scope_app.command("remove")
def scope_remove(match: str, scope: str, preset: str = "", as_json: JsonOpt = False) -> None:
    """Remove a scope tag from a match."""
    a = _app()
    res = services.scope_remove(a, match, scope, preset)
    _out(res, as_json, f"{res['match_id']}: {'removed' if res['found'] else 'did not have'} {res['removed']}")


@mtype_app.command("set")
def match_type_set(
    matches: Annotated[
        list[str], typer.Argument(help="One or more match ids (first characters are enough), or 'unknown' for all")
    ],
    match_type: Annotated[str, typer.Argument(help="official, scrim, pug, practice, trial or unknown")],
    as_json: JsonOpt = False,
) -> None:
    """Set the match type of one or more matches, e.g. `match-type set m_8080 m_b674 official` or
    `match-type set unknown official` (every match that has no type yet)."""
    a = _app()
    try:
        res = services.set_match_types(a, list(matches), match_type)
    except (ValueError, services.core.NotFound) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, _match_types_text(res))


def _match_types_text(res: dict) -> str:
    if not res["matches"]:
        return "No matches picked (no match is still of type unknown)."
    lines = [f"Match type {res['match_type']}: {len(res['changed'])} changed, {len(res['unchanged'])} already set"]
    lines += [f"  {m['match_id']}  {m['map']:<12} {m['played_at'] or '':<16}  {m['teams']}" for m in res["matches"]]
    return "\n".join(lines)


# --- analysis commands (Phase 1b) -------------------------------------------------------------------------------

MapOpt = Annotated[str | None, typer.Option("--map", help="e.g. nuke, mirage, de_ancient")]
SideOpt = Annotated[str | None, typer.Option(help="T or CT")]
RoundTypeOpt = Annotated[
    str | None,
    typer.Option(
        "--round-type",
        help="pistol, bonus, full_eco, semi_eco, force, half_buy or full_buy (eco = both ecos, full = full_buy)",
    ),
]
MatchTypeOpt = Annotated[str | None, typer.Option(help="official, scrim, pug, practice, trial")]
MatchOpt = Annotated[str | None, typer.Option(help="Only this match (id or its first characters)")]
ScopeOpt = Annotated[
    str | None,
    typer.Option(
        help="my_team, opponent, prospect, trial, benchmark[:preset] or all. Default: every match except benchmarks."
    ),
]


def _query(map_name, side, round_type, match_type, match, scope):
    from stratmax.services.analysis import Query

    return Query(
        map_name=map_name,
        side=side,
        round_type=round_type,
        match_type=match_type,
        match=match,
        scope=scope or "default",
    )


def _analysis_call(fn, *args):
    from stratmax.services.analysis import AnalysisError

    try:
        return fn(*args)
    except (AnalysisError, services.core.NotFound) as exc:
        raise typer.BadParameter(str(exc)) from exc


def _v(metric: dict | None, unit: str = "") -> str:
    if not metric or metric.get("value") is None:
        return "-"
    conf = metric.get("confidence")
    flag = "" if conf in ("medium", "high") else f" ({conf}, n={metric['n']})"
    return f"{metric['value']}{unit}{flag}"


def _header(res: dict) -> list[str]:
    s = res["sample"]
    return [
        f"  based on {s['rounds']} rounds in {s['matches']} match(es) - confidence: {s['confidence']}",
        f"  matches used: {res['scope']}",
    ]


def _footer(res: dict) -> list[str]:
    lines = ["  benchmarks: see `stratmax tier` (grades against your divisions and tier 1)"]
    lines += [f"  note: {n}" for n in res.get("notes", [])]
    return lines


def _stats_text(res: dict) -> str:
    st, p = res["stats"], res["player"]
    od, cl, ut = st["opening_duels"], st["clutches"], st["utility"]
    filt = ", ".join(f"{k}={v}" for k, v in res["filters"].items()) or "no filters"
    lines = [
        f"{p['name']} ({filt})",
        *_header(res),
        "",
        f"  K / D / A        {st['kills']['value']:.0f} / {st['deaths']['value']:.0f} / "
        f"{st['assists']['value']:.0f}   K/D {_v(st['kd'])}",
        f"  ADR              {_v(st['adr'])}",
        f"  KAST             {_v(st['kast_pct'], ' %')}",
        f"  Headshot         {_v(st['headshot_pct'], ' %')}",
        f"  SM rating        {_v(st['sm_rating'])}   (approximation of HLTV 2.0; see glossary)",
        f"  Opening duels    {od['won']} won / {od['lost']} lost, win {_v(od['win_pct'], ' %')}",
        f"  Trades           {st['trades']['trade_kills']} trade kills, {st['trades']['deaths_traded']} deaths traded",
        f"  Clutches         {cl['won']} of {cl['played']} won"
        + "".join(
            f", 1v{i}: {c['won']}/{c['played']}"
            for i, c in ((k[2:], v) for k, v in cl["by_opponents"].items())
            if c["played"]
        ),
        "  Multi-kills      " + ", ".join(f"{k}: {v}" for k, v in st["multi_kill_rounds"].items()),
        f"  Utility          {ut['damage']} damage ({ut['damage_per_round']}/round), {ut['flash_assists']} "
        f"flash assists, {ut['enemies_flashed']} enemies flashed from {ut['flashes_thrown']} flashes",
        f"  Time to death    {_v(st['time_to_death_s'], ' s')} after freeze end (median)",
        f"  Rounds won       {_v(st['round_win_pct'], ' %')}",
        "  Rounds by buy    " + ", ".join(f"{k}: {v}" for k, v in res["rounds_by_buy_type"].items()),
        *_footer(res),
    ]
    return "\n".join(lines)


@app.command("players")
def players(
    map_name: MapOpt = None, scope: ScopeOpt = None, match_type: MatchTypeOpt = None, as_json: JsonOpt = False
) -> None:
    """List players in the stored matches, most rounds first."""
    from stratmax.services.analysis import players_list

    a = _app()
    res = _analysis_call(players_list, a, _query(map_name, None, None, match_type, None, scope))
    lines = [f"{res['total']} player(s) - {res['scope']}"]
    lines += [
        f"  {p['name']:<18} {p['rounds']:>4} rounds in {p['matches']} match(es)  maps: "
        f"{', '.join(m.removeprefix('de_') for m in p['maps'])}  teams: {', '.join(p['teams']) or '-'}"
        for p in res["items"]
    ]
    _out(res, as_json, "\n".join(lines))


@app.command("stats")
def stats_cmd(
    player: Annotated[str, typer.Argument(help="Player name (any name they used) or steamid")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    match: MatchOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's stats with sample sizes, optionally split by map, side, round type, match type or match."""
    from stratmax.services.analysis import player_stats

    a = _app()
    res = _analysis_call(player_stats, a, player, _query(map_name, side, round_type, match_type, match, scope))
    _out(res, as_json, _stats_text(res))


@app.command("compare")
def compare_cmd(
    player_a: str,
    player_b: str,
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    match: MatchOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Two players side by side, each with their own sample size."""
    from stratmax.services.analysis import compare

    a = _app()
    res = _analysis_call(compare, a, player_a, player_b, _query(map_name, side, round_type, match_type, match, scope))
    sa, sb = res["a"], res["b"]
    rows = [
        ("K/D", "kd", ""),
        ("ADR", "adr", ""),
        ("KAST", "kast_pct", " %"),
        ("Headshot", "headshot_pct", " %"),
        ("SM rating", "sm_rating", ""),
        ("Time to death", "time_to_death_s", " s"),
        ("Rounds won", "round_win_pct", " %"),
    ]
    na, nb = sa["player"]["name"], sb["player"]["name"]
    lines = [
        f"{na} vs {nb}",
        f"  rounds: {sa['sample']['rounds']} vs {sb['sample']['rounds']} "
        f"(confidence {sa['sample']['confidence']} / {sb['sample']['confidence']})",
        f"  {'':<14}{na[:20]:>22}{nb[:20]:>22}{'difference':>12}",
    ]
    for label, key, unit in rows:
        d = res["difference_b_minus_a"][key]
        lines.append(
            f"  {label:<14}{_v(sa['stats'][key], unit):>22}{_v(sb['stats'][key], unit):>22}"
            f"{'' if d is None else f'{d:+}':>12}"
        )
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@app.command("timings")
def timings_cmd(
    player: Annotated[str, typer.Argument(help="Player name or steamid, a team name, or 'my team'")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    match: MatchOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """When a player or team reaches each zone, throws utility and makes first contact (seconds after freeze end)."""
    from stratmax.services.teams import timings_of

    a = _app()
    res = _analysis_call(timings_of, a, player, _query(map_name, side, round_type, match_type, match, scope))
    t = res["seconds_after_freeze_end"]
    is_team = "team" in res
    contact = t["team_first_contact"] if is_team else t["first_contact"]

    def row(label: str, r: dict) -> str:
        flag = "" if r["confidence"] in ("medium", "high") else f"  ({r['confidence']})"
        return f"    {label:<16} {r['median']:>5.1f} s   ({r['p25']:.1f}-{r['p75']:.1f} s, n={r['n']}){flag}"

    zones = t["first_player_reaches_zone" if is_team else "reach_zone"]
    what = "first player reaches zone:" if is_team else "reaches zone (first time in a round):"
    lines = [f"{res['team' if is_team else 'player']['name']} timings", *_header(res), f"  {what}"]
    lines += [row(r["zone_name"], r) for r in zones] or ["    no position data"]
    lines.append("  first throw of a round:")
    lines += [
        row(r["type"], r) + f"  thrown in {r['thrown_in_share']:.0%} of rounds, {r['throws_per_round']:.1f} per round"
        for r in t["first_throw"]
    ] or ["    none"]
    lines.append("  every throw (not the first one):")
    lines += [row(r["type"], r) for r in t["every_throw"]] or ["    none"]
    if contact:
        lines.append(row("first contact", contact).replace("    ", "  ", 1))
    fb = res["flash_before_first_contact"]
    if fb["share"] is not None:
        whose = "a flash" if is_team else "own flash"
        lines.append(
            f"  {whose} thrown before first contact in {fb['share']:.0%} of rounds "
            f"({fb['flash_first']} of {fb['rounds_with_contact']})"
        )
    tf = res.get("team_first_contact_rate") or {"value": None}
    if tf["value"] is not None:
        lines.append(f"  in the team's first fight in {tf['value']:.0%} of rounds (n={tf['n']})")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


@app.command("profile")
def profile(
    player: str,
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    match: MatchOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's habits: where they play, where they set up, their utility and whether they tend to entry."""
    from stratmax.services.analysis import player_profile

    a = _app()
    res = _analysis_call(player_profile, a, player, _query(map_name, side, round_type, match_type, match, scope))
    pos = res["positions"]
    lines = [f"{res['player']['name']} profile", *_header(res)]
    for side_name, zones in pos["setup_position"]["by_side"].items():
        n = zones[0]["of_rounds"] if zones else 0
        lines.append(
            f"  {side_name} setup position ({pos['setup_position']['seconds_after_freeze_end']:.0f} s after "
            f"freeze end, {n} rounds): " + ", ".join(f"{z['zone_name']} {z['share']:.0%}" for z in zones)
        )
    for side_name, zones in pos["time_share_by_zone"].items():
        lines.append(f"  {side_name} time spent: " + ", ".join(f"{z['zone_name']} {z['share']:.0%}" for z in zones))
    for u in res["utility"]:
        tz = ", ".join(f"{z['zone_name']} {z['count']}" for z in u["thrown_from_zones"])
        lines.append(
            f"  {u['type']:<10} {u['per_round']:.2f}/round, median {u['median_seconds']:.0f} s"
            + (f", from: {tz}" if tz else "")
        )
    t = res["tendency"]
    if t["label"]:
        lines.append(
            f"  tendency: {t['label']} (opening duel in {t['opening_duel_share']:.0%} of {t['rounds']} "
            "rounds; provisional)"
        )
    fc = res["first_contact"]
    if fc["team_first_contact_rate"] is not None:
        lines.append(
            f"  first fight of the team in {fc['team_first_contact_rate']:.0%} of rounds; own first contact "
            f"after {fc['median_seconds']} s (median)"
        )
    if res.get("team_notes"):
        lines.append("  team notes (private to you; Claude only sees the shareable ones):")
        lines += [_note_line(n) for n in res["team_notes"]]
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


zones_app = typer.Typer(no_args_is_help=True, help="Map zones (named areas).")
app.add_typer(zones_app, name="zones")


@zones_app.command("picture")
def zones_picture_cmd(
    map_name: Annotated[str, typer.Argument(help="e.g. nuke")],
    out: Annotated[Path | None, typer.Option(help="Where to save the PNG")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Draw a map's named areas on its radar, with stored positions coloured by area, to check the zone file."""
    from stratmax.services.maps import zones_picture

    a = _app()
    res = zones_picture(a, map_name, out)
    lines = [f"Saved {res['picture']}", f"  zone file: {res['zone_file'] or 'none (game place names)'}"]
    lines += [
        f"  {z['number']}. {z['name']}" + (f" ({z['samples']} positions)" if z["samples"] is not None else "")
        for z in res["areas"]
    ]
    if "share_by_source" in res:
        lines.append("  positions by source: " + ", ".join(f"{k} {v:.1%}" for k, v in res["share_by_source"].items()))
    _out(res, as_json, "\n".join(lines))


replay_app = typer.Typer(no_args_is_help=True, help="Look at one round: what happened, and where everyone was.")
app.add_typer(replay_app, name="replay")


@replay_app.command("timeline")
def replay_timeline(
    match: str, round_num: Annotated[int, typer.Argument(help="Round number")], as_json: JsonOpt = False
) -> None:
    """Everything that happened in a round, in order."""
    from stratmax.services.replay import round_timeline

    a = _app()
    res = _analysis_call(round_timeline, a, match, round_num)
    r = res["result"]
    lines = [
        f"{res['map']} round {res['round']}{_cs2r(res)}: {res['sides']['T']} (T) vs {res['sides']['CT']} (CT), "
        "score before " + ", ".join(f"{k} {v}" for k, v in res["score_before"].items()),
        f"  result: {r['winner']} won ({r['reason']}) after {r['ended_at_s']:.0f} s",
    ]
    for e in res["events"]:
        if e["event"] == "kill":
            extra = ", ".join(k for k in ("headshot", "trade", "through_smoke", "wallbang") if e.get(k))
            what = f"{e['attacker']} killed {e['victim']} ({e['weapon']}{', ' + extra if extra else ''})"
        elif e["event"] == "grenade":
            what = f"{e['player']} threw a {e['type']}"
        else:
            what = f"{e['event']} by {e['player']}" + (f" on {e['site']}" if e.get("site") else "")
        late = "  (after the round was decided)" if e.get("after_round_end") else ""
        lines.append(f"  {e['clock']:>5}  ({e['t']:>5.1f} s)  {what}{late}")
    _out(res, as_json, "\n".join(lines))


@replay_app.command("frame")
def replay_frame_cmd(
    match: str,
    round_num: Annotated[int, typer.Argument(help="Round number")],
    at: Annotated[float | None, typer.Option(help="Seconds after freeze end")] = None,
    clock: Annotated[str | None, typer.Option(help="Round clock as shown in game, e.g. 1:49")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Where everyone was at one moment: a list, and a picture of the overhead view."""
    from stratmax.services.replay import replay_frame

    a = _app()
    res = _analysis_call(replay_frame, a, match, round_num, at, clock)
    s = res["snapshot"]
    m = s["moment"]
    lines = [
        f"{s['map']} round {s['round']} at {m['clock']} ({m['seconds_after_freeze_end']} s after freeze end): "
        f"T {s['alive']['T']} alive, CT {s['alive']['CT']} alive"
    ]
    for p in s["players"]:
        state = f"{p['health']:>3} hp" if p["alive"] else "dead  "
        lines.append(
            f"  {p['side']:<2} {p['name']:<16} {state}  ${p['money']:<6} {p['primary'] or '-':<14} {p['zone'] or '-'}"
        )
    lines.append(f"  picture: {res['picture']}")
    _out(res, as_json, "\n".join(lines))


# --- my team (Phase 3a) ------------------------------------------------------------------------------------------

roster_app = typer.Typer(
    no_args_is_help=False,
    invoke_without_command=True,
    help="Your team's roster history (who played when, stand-ins, roles).",
)
app.add_typer(roster_app, name="roster")


def _parse_date(value: str | None):
    from datetime import date

    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(f"dates look like 2026-11-19, not {value!r}") from exc


@roster_app.callback()
def roster_show(
    ctx: typer.Context,
    on: Annotated[str | None, typer.Option("--on", help="Roster on this date (YYYY-MM-DD)")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Show the roster (today, or on a date) and its history."""
    if ctx.invoked_subcommand is not None:
        return
    from stratmax.services.myteam import get_roster

    a = _app()
    res = _analysis_call(get_roster, a, _parse_date(on))
    t = res["team"]
    lines = [
        f"{t['name']} ({t['region']}): {t['current_division']} -> aiming for {t['target_division']}",
        f"  roster on {res['date']}:",
    ]
    lines += [
        f"    {p['name'] or p['steamid']:<16} {p['status']:<9} {p['role'] or '':<8} since {p['since'] or 'the start'}"
        for p in res["roster"]
    ] or ["    nobody"]
    if len(res["history"]) > len(res["roster"]):
        lines.append("  history:")
        lines += [
            f"    {h['name'] or h['steamid']:<16} {h['status']:<9} {h['start'] or '...'} to {h['end'] or 'now'}"
            for h in res["history"]
        ]
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@roster_app.command("set")
def roster_set(
    player: Annotated[str, typer.Argument(help="Player name or steamid")],
    status: Annotated[str, typer.Argument(help="active, stand-in, benched, former, trial or prospect")],
    role: Annotated[str | None, typer.Option(help="entry, second, support, awp, lurker, anchor, rotator, igl")] = None,
    start: Annotated[str | None, typer.Option("--from", help="From this date (default today)")] = None,
    end: Annotated[str | None, typer.Option("--to", help="Until this date (optional)")] = None,
    note: Annotated[str | None, typer.Option(help="Short note about the change")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Record a roster change (the old entry is kept as history)."""
    from stratmax.services.myteam import set_roster_entry

    a = _app()
    try:
        res = set_roster_entry(a, player, status, role, _parse_date(start), _parse_date(end), note)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    who = res["player"]["name"] or res["player"]["steamid"]
    _out(
        res,
        as_json,
        f"{who}: {res['action']} as {status}" + (" (previous entry closed)" if res.get("closed_previous") else ""),
    )


@app.command("my-matches")
def my_matches_cmd(map_name: MapOpt = None, match_type: MatchTypeOpt = None, as_json: JsonOpt = False) -> None:
    """The stored matches your team played (recognised by its players), with results and stand-ins."""
    from stratmax.services.analysis import Query
    from stratmax.services.myteam import my_matches

    a = _app()
    res = _analysis_call(my_matches, a, Query(map_name=map_name, match_type=match_type, scope="all"))
    lines = [f"{res['team']}: {len(res['matches'])} match(es)"]
    for m in res["matches"]:
        extra = f"  stand-ins: {', '.join(m['stand_ins'])}" if m["stand_ins"] else ""
        shown = "" if m["our_name_in_demo"] == res["team"] else f" (as {m['our_name_in_demo']})"
        lines.append(
            f"  {m['match_id']}  {m['map']:<11} {m['match_type']:<8} {'W' if m['won'] else 'L'} {m['score']:<6}"
            f" vs {m['opponent']}{shown}{extra}"
        )
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@app.command("team")
def team_cmd(
    team: Annotated[str, typer.Argument(help='Team name, or "my team"')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    lineup: Annotated[str, typer.Option(help="For your team: current (today's actives) or all")] = "current",
    as_json: JsonOpt = False,
) -> None:
    """A team's round win rates by side and buy type, team totals and each player's headlines."""
    from stratmax.services.teams import team_profile

    a = _app()
    res = _analysis_call(team_profile, a, team, _query(map_name, side, round_type, match_type, None, scope), lineup)
    tt, r = res["team_totals"], res["rounds"]
    lines = [f"{res['team']['name']}: won {r['won']} of {r['total']} rounds ({r['win_pct']} %)", *_header(res)]
    lines.append("  by side: " + ", ".join(f"{k} {v['win_pct']} % of {v['rounds']}" for k, v in res["by_side"].items()))
    lines.append(
        "  by buy:  " + ", ".join(f"{k} {v['win_pct']} % of {v['rounds']}" for k, v in res["by_buy_type"].items())
    )
    od = tt["opening_duels"]
    lines.append(
        f"  opening duels won {od['won']} of {od['n']} ({od['win_pct']} %), deaths traded "
        f"{tt['deaths_traded_pct']} %, utility damage {tt['utility_damage_per_round']}/round"
    )
    lines += [
        f"    {p['name']:<16} {p['rounds']:>3} rounds  K/D {p['kd']}  ADR {p['adr']}  KAST {p['kast_pct']} %  "
        f"rating {p['sm_rating']}"
        for p in res["players"]
    ]
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@app.command("compare-lineups")
def compare_lineups_cmd(
    a_players: Annotated[list[str], typer.Option("--a", help="Players in lineup A (repeat)")],
    b_players: Annotated[list[str], typer.Option("--b", help="Players in lineup B (repeat)")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Your team with lineup A vs with lineup B, e.g. --a PlayerX --b PlayerY --map nuke --side CT."""
    from stratmax.services.myteam import compare_lineups

    a = _app()
    res = _analysis_call(compare_lineups, a, a_players, b_players, _query(map_name, side, None, None, None, None))
    lines = [f"{res['team']}: with {', '.join(a_players)} vs with {', '.join(b_players)}"]
    for key in ("lineup_a", "lineup_b"):
        g = res[key]
        if g["rounds"]:
            rr = g["results"]["rounds"]
            sides = ", ".join(f"{k} {v['win_pct']} %" for k, v in g["results"]["by_side"].items())
            lines.append(
                f"  with {', '.join(g['with'])}: won {rr['won']} of {rr['total']} rounds ({rr['win_pct']} %, "
                f"{rr['confidence']}); {sides}"
            )
        else:
            lines.append(f"  with {', '.join(g['with'])}: {g.get('note')}")
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


# --- team notes, pressure, vision (Phase 3b) ---------------------------------------------------------------------

notes_app = typer.Typer(
    invoke_without_command=True,
    help="Private team notes about your players (coaching observations, never diagnoses).",
)
app.add_typer(notes_app, name="notes")


def _fields(values: list[str] | None) -> dict[str, str] | None:
    if not values:
        return None
    out = {}
    for v in values:
        k, sep, val = v.partition("=")
        if not sep:
            raise typer.BadParameter(f"fields look like name=value, e.g. colorblind_type=deuteranopia (got {v!r})")
        out[k.strip()] = val.strip()
    return out


def _note_line(n: dict) -> str:
    flags = []
    if n["private"]:
        flags.append("private")
    elif not n["share_with_ai"]:
        flags.append("not shared with AI")
    fields = ", ".join(f"{k}={v}" for k, v in (n["fields"] or {}).items())
    head = f"  {n['id']}  {n['date']}  {n['player']['name'] or n['player']['steamid']:<14} {n['category']:<8}"
    return (
        head
        + (f" [{', '.join(flags)}]" if flags else "")
        + f"\n      {n['text']}"
        + (f"\n      ({fields})" if fields else "")
    )


def _notes_call(fn, *args, **kwargs):
    from stratmax.services.notes import NoteError

    try:
        return fn(*args, **kwargs)
    except (NoteError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@notes_app.callback()
def notes_list(
    ctx: typer.Context,
    player: Annotated[str | None, typer.Option(help="Only this player's notes")] = None,
    category: Annotated[str | None, typer.Option(help="vision, mental, role, comms, hardware or other")] = None,
    as_json: JsonOpt = False,
) -> None:
    """List team notes (all of them: this is your own PC)."""
    if ctx.invoked_subcommand is not None:
        return
    from stratmax.services.notes import Notes

    res = _notes_call(Notes(_app()).list, player, category)
    lines = [f"{len(res['notes'])} note(s)"] + [_note_line(n) for n in res["notes"]]
    lines += [f"  note: {x}" for x in res["notes_about_notes"]]
    _out(res, as_json, "\n".join(lines))


@notes_app.command("add")
def notes_add(
    player: Annotated[str, typer.Argument(help="Roster player's name or steamid")],
    category: Annotated[str, typer.Argument(help="vision, mental, role, comms, hardware or other")],
    text: Annotated[str, typer.Argument(help="The note (put it in quotes)")],
    field: Annotated[
        list[str] | None, typer.Option(help="name=value, repeatable (e.g. colorblind_type=deuteranopia)")
    ] = None,
    on: Annotated[str | None, typer.Option("--date", help="Date of the note (default today)")] = None,
    author: Annotated[str | None, typer.Option(help="Who wrote it (default owner)")] = None,
    private: Annotated[bool, typer.Option("--private", help="Keep it on this PC only")] = False,
    no_share: Annotated[bool, typer.Option("--no-share", help="Never send it to an AI client")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Add a note. vision/mental notes only for players on your roster; prospects get gameplay notes only."""
    from stratmax.services.notes import Notes

    n = _notes_call(
        Notes(_app()).add, player, category, text, _fields(field), _parse_date(on), author, not no_share, private
    )
    _out(n, as_json, "saved:\n" + _note_line(n))


@notes_app.command("edit")
def notes_edit(
    note_id: Annotated[str, typer.Argument(help="Note id (from `stratmax notes`)")],
    text: Annotated[str | None, typer.Option(help="New text")] = None,
    category: Annotated[str | None, typer.Option(help="New category")] = None,
    field: Annotated[list[str] | None, typer.Option(help="name=value; replaces all fields")] = None,
    on: Annotated[str | None, typer.Option("--date", help="New date")] = None,
    private: Annotated[bool | None, typer.Option("--private/--not-private", help="Keep on this PC only")] = None,
    share: Annotated[bool | None, typer.Option("--share/--no-share", help="May an AI client see it")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Change a note."""
    from stratmax.services.notes import Notes

    n = _notes_call(Notes(_app()).update, note_id, text, category, _fields(field), _parse_date(on), share, private)
    _out(n, as_json, "updated:\n" + _note_line(n))


@notes_app.command("delete")
def notes_delete(
    note_id: Annotated[str, typer.Argument(help="Note id (from `stratmax notes`)")],
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask again")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Delete a note."""
    from stratmax.services.notes import Notes

    if not yes and not typer.confirm(f"Delete note {note_id}?", default=False):
        raise typer.Exit(1)
    res = _notes_call(Notes(_app()).delete, note_id)
    _out(res, as_json, f"deleted {res['deleted']}")


def _metric(m: dict | None, fmt: str = "{:.2f}") -> str:
    if not m or m.get("value") is None:
        return "-"
    return fmt.format(m["value"])


@app.command("pressure")
def pressure_cmd(
    player: Annotated[str, typer.Argument(help='Player name or steamid, or "my team"')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """How a player plays under pressure (after lost rounds, match point, failed buys, clutches) vs their other
    rounds."""
    from stratmax.services.pressure import pressure_report

    res = _analysis_call(pressure_report, _app(), player, _query(map_name, side, None, match_type, None, scope))
    lines = []
    reports = res.get("players") or [res]
    title = res.get("team") or res["player"]["name"]
    lines.append(f"{title}: pressure report")
    lines += _header(res)
    for r in reports:
        if len(reports) > 1:
            lines.append(f"\n  {r['player']['name']} ({r['rounds']} rounds)")
        if not r.get("situations"):
            lines.append(f"    {r.get('note', 'no rounds')}")
            continue
        for s, e in r["situations"].items():
            if s == "after_teammate_death":
                b, af = e["before_first_teammate_death"], e["after_first_teammate_death"]
                lines.append(
                    f"    {'fights before/after a teammate dies':<38} {b['win_pct'] or 0:.0f} % of {b['fights']} / "
                    f"{af['win_pct'] or 0:.0f} % of {af['fights']}"
                )
                continue
            extra = ""
            if s == "clutch" and e.get("clutches"):
                c = e["clutches"]
                extra = f"  won {c['won']} of {c['played']}"
            lines.append(f"    {s.replace('_', ' '):<38} {e['rounds']:>3} rounds ({e['confidence']}){extra}")
        lines += [f"    - {o}" for o in r.get("observations", [])] or ["    - no difference large enough to note"]
        if r.get("related_notes"):
            lines.append(f"    mental notes: {len(r['related_notes'])} (see `stratmax notes --player ...`)")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


@app.command("vision")
def vision_cmd(
    player: Annotated[str, typer.Argument(help="Player name or steamid")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    zone: Annotated[str | None, typer.Option(help="Only this zone, listing every fight and its round")] = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's fight win rate by zone, and at your marked low-contrast spots vs elsewhere."""
    from stratmax.services.vision import vision_check

    res = _analysis_call(vision_check, _app(), player, _query(map_name, side, None, match_type, None, None), zone)
    o = res["fights_overall"]
    lines = [f"{res['player']['name']} on {res['map']}: vision check", *_header(res)]
    lines.append(f"  fights: won {o['won']} of {o['fights']} ({o['win_pct'] or 0:.0f} %)")
    for z in res["fights_by_zone"][: None if zone else 10]:
        lines.append(
            f"    {z['zone_name']:<20} {z['win_pct']:.0f} % of {z['fights']} in {z['rounds']} rounds"
            f" ({z['confidence']})"
        )
        if zone:
            for x in z["fights_in"]:
                lines.append(
                    f"      {x['match_id']} round {x['round']:>2} {x.get('side', ''):<2} "
                    f"vs {x.get('opponent') or '?'}: "
                    f"{x['result']} at {x.get('seconds_after_freeze_end', 0):.0f} s"
                )
    if not zone:
        lines.append("  (add --zone NAME to list that zone's fights and the rounds they came from)")
    lc = res["low_contrast"]
    if "missing" in lc:
        lines.append(f"  low-contrast spots: {lc['missing']}")
    else:
        a, e = lc["at_low_contrast_spots"], lc["elsewhere"]
        lines.append(
            f"  at low-contrast spots: {a['win_pct'] or 0:.0f} % of {a['fights']} fights; elsewhere "
            f"{e['win_pct'] or 0:.0f} % of {e['fights']}"
        )
    if res.get("vision_notes"):
        lines.append(f"  vision notes: {len(res['vision_notes'])}")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


@app.command("habits")
def habits_cmd(
    team: Annotated[str, typer.Argument(help='Team name, or "my team"')] = "my team",
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    lineup: Annotated[str, typer.Option(help="current or all (my team only)")] = "current",
    as_json: JsonOpt = False,
) -> None:
    """A team's habits on a map: CT setups and stacks, T site split by buy, executes, retake vs save."""
    from stratmax.services.teams import team_habits

    res = _analysis_call(team_habits, _app(), team, _query(map_name, side, round_type, match_type, None, scope), lineup)
    lines = [f"{res['team']['name']} on {res['map']}: team habits", *_header(res)]
    for side_name, b in res["setups"].items():
        lines.append(
            f"  {side_name} setups at setup time ({b['rounds']} rounds with everyone alive, {b['confidence']}):"
        )
        lines += [f"    {f['formation']:<28} {f['rounds']:>3} rounds ({f['share']:.0%})" for f in b["formations"]]
        lines.append("    zones held: " + ", ".join(f"{z['zone']} {z['share']:.0%}" for z in b["zones_held"][:8]))
        if b.get("stacks"):
            lines.append(
                "    stacks (3+ on a site): "
                + ", ".join(f"{s} {v['rounds']} ({v['share']:.0%})" for s, v in b["stacks"].items())
            )
    ss = res.get("site_split_T")
    if ss:
        lines.append("  T site split (hit site by buy):")
        for label, blk in [("all", ss["all"]), *ss["by_buy_type"].items()]:
            lines.append(
                f"    {label:<7} {blk['rounds']:>3} rounds: A {blk['A']['share']:.0%}, B {blk['B']['share']:.0%}, "
                f"no hit {blk['no_hit']['share']:.0%} ({blk['confidence']})"
            )
    for site, e in res.get("executes_T", {}).items():
        u = e["utility_per_hit"]
        lines.append(
            f"  {site} hits: {e['rounds']} rounds, at {e['hit_seconds_median']:.0f} s (median), "
            f"{e['players_on_site_median']:.0f} players on site; per hit {u['smokes']:.1f} smokes, "
            f"{u['flashes']:.1f} flashes, {u['molotovs']:.1f} molotovs ({e['confidence']})"
        )
    pp = res.get("after_plant_CT")
    if pp:
        for label in ("all", "with_man_advantage_or_even", "outnumbered"):
            b = pp.get(label)
            if b:
                lines.append(
                    f"  after a plant ({label.replace('_', ' ')}): {b['rounds']} rounds, retake "
                    f"{b['retake']['rounds']}, save {b['save']['rounds']}, caught {b['caught']['rounds']}; "
                    f"retakes won {b['retakes_won']['rounds']} of {b['retakes_won']['of']}"
                )
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


inbox_app = typer.Typer(invoke_without_command=True, help="The inbox folder(s) StratMax takes new demos from.")
app.add_typer(inbox_app, name="inbox")


def _inbox_text(res: dict) -> str:
    lines = ["Inbox folder(s):"]
    for f in res["folders"]:
        state = f"{f['demo_files']} demo file(s) waiting" if f["exists"] else "does not exist yet"
        lines.append(f"  {f['path']}  ({state}): your team's demos, opponents, scrims")
        if f["exists"] and f["benchmark_folders"]:
            lines.append("    benchmark demos go in their own folder (tagged for that preset, never as your team):")
            for b in f["benchmark_folders"]:
                lines.append(f"      {b['path']}  ({b['demo_files']} demo files)")
            if res["map_folders"]:
                lines.append(f"    each has a folder per map ({', '.join(res['map_folders'])}); any subfolder works")
    if not res["folders"]:
        lines.append("  none set")
    lines.append(f"  new downloads are stored as match type: {res['default_match_type']}")
    lines += [f"  note: {n}" for n in res["notes"]]
    return "\n".join(lines)


@inbox_app.callback()
def inbox_show(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """Show the inbox folder(s)."""
    if ctx.invoked_subcommand is not None:
        return
    res = services.core.inbox_folders(_app())
    _out(res, as_json, _inbox_text(res))


def _inbox_change(path: str, mode: str, create: bool, as_json: bool) -> None:
    try:
        res = services.core.change_inbox(_app(), path, mode, create)
    except (ValueError, ConfigError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, "Inbox folder(s) now:\n" + "\n".join(f"  {p}" for p in res["folders"]))


@inbox_app.command("set")
def inbox_set(
    path: Annotated[str, typer.Argument(help="Full path of the folder (put it in quotes if it has spaces)")],
    create: Annotated[bool, typer.Option("--create", help="Create the folder if it doesn't exist")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Use this folder as the inbox (replaces the current one)."""
    _inbox_change(path, "set", create, as_json)


@inbox_app.command("add")
def inbox_add(
    path: Annotated[str, typer.Argument(help="Full path of the folder")],
    create: Annotated[bool, typer.Option("--create", help="Create the folder if it doesn't exist")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Watch one more folder as well."""
    _inbox_change(path, "add", create, as_json)


@inbox_app.command("remove")
def inbox_remove(
    path: Annotated[str, typer.Argument(help="Full path of the folder")], as_json: JsonOpt = False
) -> None:
    """Stop using a folder as an inbox (the folder and its files are left alone)."""
    _inbox_change(path, "remove", False, as_json)


@inbox_app.command("match-type")
def inbox_match_type(
    match_type: Annotated[str, typer.Argument(help="official, scrim, pug, practice, trial or unknown")],
    as_json: JsonOpt = False,
) -> None:
    """Set the match type that new downloads from the inbox get."""
    try:
        res = services.core.set_inbox_match_type(_app(), match_type)
    except (ValueError, ConfigError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, f"New inbox downloads will be stored as: {res['default_match_type']}")


def _inbox_menu() -> None:
    _run(inbox_show, _NoSub(), as_json=False)
    text = _ask("New inbox folder (type or drag a folder here; Enter to keep it): ")
    if text:
        path = str(_clean_path(text))
        create = True
        if not Path(path).exists():
            create = (_ask(f"{path} doesn't exist. Create it? (y/n): ") or "").lower().startswith("y")
        if create:
            _run(inbox_set, path, create=not Path(path).exists(), as_json=False)
    mtype = _ask("Match type for new inbox downloads (official/scrim/pug/practice/trial/unknown; Enter to keep it): ")
    if mtype:
        _run(inbox_match_type, mtype, as_json=False)


@app.command("positioning")
def positioning_cmd(
    player: Annotated[str, typer.Argument(help="Player name or steamid")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    round_type: RoundTypeOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's duels by area: wins and losses, best and worst spots, and what the lost duels had in common."""
    from stratmax.services.positioning import positioning_report

    res = _analysis_call(
        positioning_report, _app(), player, _query(map_name, side, round_type, match_type, None, scope)
    )
    d = res["duels"]
    lines = [f"{res['player']['name']} on {res['map']}: positioning", *_header(res)]
    lines.append(
        f"  duels: {d['duels']} (won {d['won']}, lost {d['lost']}, other {d['other_or_disengaged']}), "
        f"win {d['win_pct']} % ({d['confidence']}); crosshair {d['median_crosshair_angle']} deg off, "
        f"speed at first shot {d['median_speed_at_first_shot']} u/s (medians)"
    )
    lines.append(
        "  in lost duels: "
        + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in res["duels_with_context"]["in_lost_duels"].items() if v)
    )
    lines.append("  by area (duels, win %, rounds played through, round win %, deaths traded):")
    for z in res["by_zone"][:12]:
        rp = z["rounds_played_through"]
        lines.append(
            f"    {z['zone_name']:<18} {z['duels']:>3} duels  {z['win_pct'] if z['win_pct'] is not None else '-':>5} %"
            f"  {rp['rounds']:>3} rounds  {rp['round_win_pct'] if rp['round_win_pct'] is not None else '-':>5} %"
            f"  traded {z['deaths_traded_pct'] if z['deaths_traded_pct'] is not None else '-'} %"
        )
    if res["best_spots"]:
        lines.append(
            "  best spots: " + ", ".join(f"{s['zone']} {s['win_pct']} % of {s['duels']}" for s in res["best_spots"])
        )
    for s in res["worst_spots"]:
        lines.append(
            f"  worst: {s['zone']} {s['win_pct']} % of {s['duels']}"
            + (f" - {s['observation']}" if s.get("observation") else "")
        )
    lines.append("  (stratmax zone-duels PLAYER --map MAP --zone AREA lists every duel in one area)")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


@app.command("zone-duels")
def zone_duels_cmd(
    who: Annotated[str, typer.Argument(help='Player name or steamid, a team name, or "my team"')],
    map_name: MapOpt = None,
    zone: Annotated[str, typer.Option(help="The area, e.g. 'Outside Red'")] = "",
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Every duel in one area, with its round, opponent and context (to check in the demo)."""
    from stratmax.services.positioning import zone_performance

    if not zone:
        raise typer.BadParameter("give the area with --zone, e.g. --zone 'Outside Red'")
    res = _analysis_call(zone_performance, _app(), who, _query(map_name, side, None, match_type, None, scope), zone)
    s = res["summary"]
    title = (res.get("player") or res.get("team"))["name"]
    lines = [
        f"{title} in {res['zone']['zone_name']} ({res['map']}): {s['duels']} duels, win {s['win_pct']} %",
        *_header(res),
    ]
    for d in res["duels"]:
        flags = [k for k in ("alone", "blinded", "smoke_between", "in_fire") if d.get(k)]
        lines.append(
            f"  {d['match_id']} r{d['round']:>2}{_cs2r(d)} tick {d['start_tick']:>6} ({d.get('seconds') or 0:.1f} s)"
            f" {d.get('side') or ''}"
            f" {d['player'] or ''} vs {d['opponent'] or '?'}: {d['result']}, {d.get('weapon') or '?'} at "
            f"{d.get('distance') or 0:.0f} u, hp {d.get('health')}, seen by {d.get('exposed_to')}, "
            f"trade support {d.get('trade_support')}, crosshair {d.get('crosshair_angle')} deg"
            + (f" [{', '.join(flags)}]" if flags else "")
        )
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


def _m_positioning() -> None:
    who = _ask("Player name (or steamid): ")
    m = _ask("Map (e.g. nuke): ") if who else None
    if who and m:
        side = _ask("Side (T or CT; Enter for both): ") or None
        _run(positioning_cmd, who, map_name=m, side=side, round_type=None, match_type=None, scope=None, as_json=False)


def _m_zone_duels() -> None:
    who = _ask("Player or team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke): ")
    z = _ask("Area (e.g. Outside Red): ") if m else None
    if m and z:
        _run(zone_duels_cmd, who, map_name=m, zone=z, side=None, match_type=None, scope=None, as_json=False)


@app.command("movement")
def movement_cmd(
    player: Annotated[str, typer.Argument(help="Player name or steamid")],
    map_name: MapOpt = None,
    side: SideOpt = None,
    match_type: MatchTypeOpt = None,
    scope: ScopeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's movement: time to position, counter-strafing, peek style, jumps, sound, routes, predictability."""
    from stratmax.services.movement import movement_report

    res = _analysis_call(movement_report, _app(), player, _query(map_name, side, None, match_type, None, scope))
    lines = [f"{res['player']['name']} on {res['map']}: movement", *_header(res)]
    for side_name, b in res["time_to_position"].items():
        lines.append(
            f"  {side_name}: reaches {b['usual_zone']} in {b['median_seconds']} s (median; teammates "
            f"{b.get('teammates_median_seconds')} s), late in {b['late_rounds']} of {b['rounds_reached']} rounds; "
            f"round win {b['round_win_pct_on_time']} % on time vs {b['round_win_pct_late']} % late"
        )
    cs = res["counter_strafing"]
    lines.append(
        f"  counter-strafing: {cs['accurate_speed_pct']} % of {cs['shots']} shots at accurate speed "
        f"(median {cs['median_speed']} u/s)"
    )
    for k in ("accurate", "moving"):
        d = cs.get(f"duel_win_pct_first_shot_{k}")
        if d:
            lines.append(f"    duels with the first shot {k}: won {d['win_pct']} % of {d['duels']}")
    if res["peek_style"]:
        lines.append(
            "  peeks: "
            + ", ".join(
                f"{s.replace('_', ' ')} {b['win_pct']} % of {b['decided']}" for s, b in res["peek_style"].items()
            )
        )
    j = res["jumps"]
    if "missing" in j:
        lines.append(f"  jumps: {j['missing']}")
    else:
        lines.append(f"  jumps at known spots: made {j.get('made', 0)} of {j['attempts']} ({j.get('success_pct')} %)")
        for s in j["by_spot"][:6]:
            lines.append(
                f"    {s['name']:<24} {s['made']}/{s['attempts']} made, {s['retries']} retries, "
                f"{s['time_lost_s']} s lost, fall damage {s['fall_damage']}"
            )
    so = res["sound"]
    lines.append(
        f"  sound: {so['loud_moments_per_round']} loud moments per round near enemies, "
        f"{so['followed_by_being_hit_pct']} % followed by being hit"
    )
    r = res["routes"]
    if "missing" not in r:
        lines.append(f"  routes: {r['median_ratio']} x the shortest (median), {r['rounds_over_1_5']} long detours")
    for side_name, p in res["predictability"].items():
        lines.append(
            f"  {side_name}: same spot ({p['usual_zone']}) in {p['same_spot_share']:.0%} of {p['of_rounds']} rounds"
        )
    lines.append(f"  grades: {res['grades']['missing']}")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


jumps_app = typer.Typer(no_args_is_help=True, help="Jump spots: draft them from the demos, and players' results.")
app.add_typer(jumps_app, name="jumps")


@jumps_app.command("discover")
def jumps_discover(map_name: Annotated[str, typer.Argument(help="Map, e.g. nuke")], as_json: JsonOpt = False) -> None:
    """Draft mapdata/<map>/jumps@<today>.yaml from climbing jumps in the stored demos, for you to name."""
    from stratmax.services.movement import discover_jump_spots

    try:
        res = discover_jump_spots(_app(), map_name)
    except (ValueError, ConfigError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    lines = [f"Drafted {len(res['spots'])} jump spots from {res['matches_used']} matches: {res['file']}"]
    lines += [
        f"  j{i}: {s['zone_from']} -> {s['zone_to']}, {s['gain']} units up, seen {s['climbs_seen']} times"
        for i, s in enumerate(res["spots"], start=1)
    ]
    lines.append("  Open the file to name each spot and delete wrong ones (`stratmax zones picture` helps find them).")
    _out(res, as_json, "\n".join(lines))


@jumps_app.command("stats")
def jumps_stats(
    player: Annotated[str, typer.Argument(help="Player name or steamid")],
    map_name: MapOpt = None,
    spot: Annotated[str | None, typer.Option(help="Only this spot (id or name)")] = None,
    as_json: JsonOpt = False,
) -> None:
    """A player's jumps at the known spots: made, missed, retries, time lost, fall damage and each miss."""
    from stratmax.services.movement import jump_stats

    res = _analysis_call(jump_stats, _app(), player, _query(map_name, None, None, None, None, None), spot)
    lines = [f"{res['player']['name']} on {res['map']}: jumps ({res['spots_file']})", *_header(res)]
    for s in res["by_spot"]:
        lines.append(
            f"  {s['name']}: {s['made']}/{s['attempts']} made, {s['retries']} retries, {s['time_lost_s']} s lost"
        )
        lines += [f"    missed: {m['match_id']} round {m['round']}{_cs2r(m)} tick {m['tick']}" for m in s["misses"]]
    if not res["by_spot"]:
        lines.append("  no attempts at the known spots")
    lines += _footer(res)
    _out(res, as_json, "\n".join(lines))


@jumps_app.command("picture")
def jumps_picture(map_name: Annotated[str, typer.Argument(help="Map, e.g. nuke")], as_json: JsonOpt = False) -> None:
    """Draw the map's jump spots as numbered arrows on the radar (docs/maps/<map>-jumps.png)."""
    from stratmax.services.movement import jump_spots_picture

    res = _analysis_call(jump_spots_picture, _app(), map_name)
    lines = [f"Saved {res['picture']} ({res['spots']} spots from {res['file']})"]
    lines += [f"  {str(s['id']).lstrip('j'):>3}. {s['name']}" for s in res["list"]]
    _out({k: v for k, v in res.items() if k != "list"}, as_json, "\n".join(lines))


@jumps_app.command("name")
def jumps_name(
    map_name: Annotated[str, typer.Argument(help="Map, e.g. nuke")],
    spot: Annotated[str, typer.Argument(help="Spot number (from the picture) or id, e.g. 3 or j3")],
    name: Annotated[str | None, typer.Argument(help="New name, e.g. 'Hut roof boost'")] = None,
    purpose: Annotated[str | None, typer.Option(help="What the jump is for")] = None,
    kind: Annotated[str | None, typer.Option(help="jump, boost or ladder")] = None,
    delete: Annotated[bool, typer.Option("--delete", help="Remove this spot (not a real jump spot)")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Name, describe or delete one jump spot, without editing the file by hand."""
    from stratmax.services.movement import edit_jump_spot

    try:
        res = edit_jump_spot(_app(), map_name, spot, name, purpose, kind, delete)
    except (ValueError, ConfigError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _out(res, as_json, f"Spot {res['spot']} {res['action']}" + (f": {res['name']}" if not delete else ""))


def _open_file(path: str) -> None:
    """Open a picture with Windows' default viewer (menu only; ignored where that isn't possible)."""
    if os.name == "nt":
        with contextlib.suppress(OSError):
            os.startfile(path)  # noqa: S606 - the owner's own picture, opened on request


def _m_jumps_name() -> None:
    from stratmax.services.movement import jump_spots_picture

    m = _ask("Map (e.g. nuke): ")
    if not m:
        return
    try:
        res = jump_spots_picture(_app(), m)
    except Exception as exc:  # shown as a message, the menu stays open
        typer.echo(f"Problem: {exc}")
        return
    typer.echo(f"The picture with the numbered spots: {res['picture']}")
    _open_file(res["picture"])
    while True:
        spots = jump_spots_picture(_app(), m)["list"]
        typer.echo("\n" + "\n".join(f"  {str(s['id']).lstrip('j'):>3}. {s['name']}" for s in spots))
        num = _ask("Spot number to name (d NUMBER to delete it, Enter when done): ")
        if not num:
            return
        if num.lower().startswith("d"):
            target = num[1:].strip()
            if target and (_ask(f"Delete spot {target}? (y/n): ") or "").lower().startswith("y"):
                _run(jumps_name, m, target, None, purpose=None, kind=None, delete=True, as_json=False)
            continue
        new = _ask("Name (e.g. Hut roof boost): ")
        if new:
            purpose = _ask("What is it for? (Enter to skip): ") or None
            _run(jumps_name, m, num, new, purpose=purpose, kind=None, delete=False, as_json=False)


presets_app = typer.Typer(invoke_without_command=True, help="Benchmark presets (tier 1, ESEA divisions).")
app.add_typer(presets_app, name="presets")


@presets_app.callback()
def presets_list(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """List the benchmark presets and how many matches each has."""
    if ctx.invoked_subcommand is not None:
        return
    from stratmax.services.benchmarks import list_presets

    res = _analysis_call(list_presets, _app())
    lines = ["Benchmark presets:"]
    for p in res["presets"]:
        role = f"  <- your {p['your_reference']}" if p["your_reference"] else ""
        maps = ", ".join(f"{m} {n}" for m, n in p["by_map"].items()) or "no matches yet"
        lines.append(f"  {p['id']:<22} {p['name']:<34} {p['matches_counted']} counted ({maps}){role}")
    lines.append("  add a match: stratmax scope add MATCH benchmark --preset ID")
    _out(res, as_json, "\n".join(lines))


@presets_app.command("status")
def presets_status(
    preset: Annotated[str, typer.Argument(help="Preset id, e.g. tier1")], as_json: JsonOpt = False
) -> None:
    """One preset: its rules, matches per map (thin or not) and matches left out with the reason."""
    from stratmax.services.benchmarks import preset_status

    res = _analysis_call(preset_status, _app(), preset)
    p, r = res["preset"], res["rules"]
    lines = [f"{p['name']} ({p['id']})", f"  rules: {r}"]
    lines += [
        f"  {m['map']:<11} {m['matches']} matches{' (thin)' if m['thin'] else ''}: {', '.join(m['teams'])}"
        for m in res["by_map"]
    ] or ["  no matches counted"]
    lines += [f"  left out: {x['match_id']} {x['map']} - {x['reason']}" for x in res["left_out"]]
    _out(res, as_json, "\n".join(lines))


@app.command("tier")
def tier_cmd(
    who: Annotated[str, typer.Argument(help='Player, team name, or "my team"')],
    map_name: MapOpt = None,
    side: SideOpt = None,
    preset: Annotated[
        str | None, typer.Option(help="Only this preset (default: current, target division, tier 1)")
    ] = None,
    match_type: MatchTypeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Grades against the current division, the target division and tier 1 (0-100 = share of the benchmark beaten)."""
    from stratmax.services.benchmarks import compare_to_tier

    res = _analysis_call(compare_to_tier, _app(), who, _query(map_name, side, None, match_type, None, None), preset)
    ident = res.get("player") or res.get("team")
    lines = [f"{ident['name']}: compared with the benchmarks", *_header(res)]
    for label, ref in res["references_used"].items():
        lines.append(
            f"  {label}: " + (f"{ref['name']} ({ref['matches']} matches)" if "missing" not in ref else ref["missing"])
        )
    for k in res["kpis"]:
        cells = []
        for label, ref in k["references"].items():
            if "missing" in ref:
                cells.append(f"{label}: -")
            else:
                cells.append(
                    f"{label}: grade {ref['grade']:.0f} (median {ref['median']}{', thin' if ref['thin'] else ''})"
                )
        lines.append(f"    {k['label']:<28} {k['value']!s:>8} (n={k['n']})  " + "; ".join(cells))
    lines += [f"  - {o}" for o in res["observations"]]
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@app.command("gaps")
def gaps_cmd(
    who: Annotated[str, typer.Argument(help='Player, team name, or "my team"')] = "my team",
    map_name: MapOpt = None,
    target: Annotated[
        str | None, typer.Option(help="Preset to measure against (default: your target division)")
    ] = None,
    as_json: JsonOpt = False,
) -> None:
    """Where a player or team is furthest behind the target division."""
    from stratmax.services.benchmarks import gap_report

    res = _analysis_call(gap_report, _app(), who, _query(map_name, None, None, None, None, None), target)
    ident = res.get("player") or res.get("team")
    lines = [f"{ident['name']}: gaps to {res['target']}", *_header(res)]
    lines += [
        f"  {g['kpi']:<28} {g['value']} vs median {g['target_median']} (grade {g['grade']:.0f}, n={g['n']})"
        for g in res["gaps"]
    ] or ["  nothing could be compared yet"]
    if res["not_compared"]:
        lines.append(f"  not compared: {len(res['not_compared'])} KPIs ({res['not_compared'][0]['why']})")
    _out(res, as_json, "\n".join(lines))


mistakes_app = typer.Typer(invoke_without_command=True, help="Mistake log: flagged moments to watch back in CS2.")
app.add_typer(mistakes_app, name="mistakes")


@mistakes_app.callback()
def mistakes_list(
    ctx: typer.Context,
    who: Annotated[str | None, typer.Option("--player", help='Player, or "my team" (default: everyone)')] = None,
    map_name: MapOpt = None,
    match: MatchOpt = None,
    kind: Annotated[list[str] | None, typer.Option("--type", help="Only this type (repeatable)")] = None,
    limit: Annotated[int, typer.Option(help="Show at most this many")] = 40,
    as_json: JsonOpt = False,
) -> None:
    """List flagged moments with the CS2 commands to watch them."""
    if ctx.invoked_subcommand is not None:
        return
    from stratmax.services.mistakes import mistake_log

    res = _analysis_call(mistake_log, _app(), who, _query(map_name, None, None, None, match, None), kind or None, limit)
    lines = [f"Mistake log: {res['total']} moments " + ", ".join(f"{k} {v}" for k, v in res["counts"].items())]
    lines += _header(res)
    for e in res["entries"]:
        lines.append(
            f"  {e['match_id']} r{e['round']:>2}{_cs2r(e)} {e['player'] or e['steamid']}: {e['type']} - "
            f"{e['explanation']}"
        )
        lines.append(f"      CS2: {e['cs2']['playdemo']}  then  {e['cs2']['goto']}")
    lines.append(
        "  first run `stratmax mistakes export MATCH` once per match (copies a playable demo into CS2's folder)"
    )
    _out(res, as_json, "\n".join(lines))


@mistakes_app.command("export")
def mistakes_export(
    match: Annotated[str, typer.Argument(help="Match id (first characters are enough)")], as_json: JsonOpt = False
) -> None:
    """Copy a match into CS2's folder and list its flagged moments (sm1, sm2, ... in the CS2 console)."""
    from stratmax.services.mistakes import export_demo

    res = _analysis_call(export_demo, _app(), match)
    lines = [f"Ready: {res['file']} ({res['bytes'] / 1e6:.0f} MB) and {res['cfg']}", "", "In CS2:"]
    lines += [f"  {i}. {s}" for i, s in enumerate(res["steps"], start=1)]
    lines.append("")
    lines.append(f"Your team's flagged moments in this match ({len(res['moments'])}):")
    lines += [
        f"  {m['alias']:<5} round {m['round']:>2}{_cs2r(m)} {m['player'] or ''}: {m['explanation']}   ({m['command']})"
        for m in res["moments"]
    ] or ["  none"]
    _out(res, as_json, "\n".join(lines))


def _cs2r(row: dict) -> str:
    """(CS2 round N)" when CS2's demo player numbers the round differently (it counts the knife round; D-081)."""
    c = row.get("cs2_round")
    return f" (CS2 round {c})" if c is not None and c != row.get("round") else ""


def _m_tier() -> None:
    who = _ask("Player or team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(tier_cmd, who, map_name=m, side=None, preset=None, match_type=None, as_json=False)


def _m_gaps() -> None:
    who = _ask("Player or team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(gaps_cmd, who, map_name=m, target=None, as_json=False)


def _m_mistakes() -> None:
    who = _ask("Player (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke): ")
    if m:
        _run(mistakes_list, _NoSub(), who=who, map_name=m, match=None, kind=None, limit=40, as_json=False)


def _m_export() -> None:
    ref = _ask("Match id to copy into CS2 (first characters are enough): ")
    if ref:
        _run(mistakes_export, ref, as_json=False)


def _m_presets() -> None:
    _run(presets_list, _NoSub(), as_json=False)
    p = _ask("Preset id for details (Enter to skip): ")
    if p:
        _run(presets_status, p, as_json=False)


wantlist_app = typer.Typer(invoke_without_command=True, help="Benchmark want-lists: which demos to download by hand.")
app.add_typer(wantlist_app, name="wantlist")


def _wl_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ValueError, services.core.NotFound) as exc:
        raise typer.BadParameter(str(exc)) from exc


@wantlist_app.callback()
def wantlist_show(
    ctx: typer.Context,
    preset: Annotated[str | None, typer.Option(help="Only this preset (e.g. tier1)")] = None,
    as_json: JsonOpt = False,
) -> None:
    """What each benchmark preset still needs, with links to open by hand (StratMax never downloads from HLTV)."""
    if ctx.invoked_subcommand is not None:
        return
    from stratmax.services.wantlist import want_list

    res = _wl_call(want_list, _app(), preset)
    lines = []
    for w in res["want_lists"]:
        t = w["targets"]
        lines.append(f"{w['name']} ({w['preset']}): {w['missing_maps']} maps still missing")
        if "missing" in t:
            lines.append(f"  {t['missing']} (stratmax wantlist targets {w['preset']} --team ... --map ...)")
        else:
            lines.append(
                f"  targets: {', '.join(t['teams'])} on {', '.join(t['maps'])}, {t['per_team_per_map']} maps each"
            )
        for r in w["by_team_and_map"]:
            if r["missing"]:
                lines.append(
                    f"    {r['team']:<18} {r['map']:<11} have {r['have']}/{r['want']}  find: {r['find_on_hltv']}"
                )
        for i in w["checklist"]:
            lines.append(f"  [{i['item_id']}] to download: {i['url']}")
        lines += [f"  [{i['item_id']}] done: {i['url']} -> {', '.join(i['match_ids'])}" for i in w["done"]]
    if not res["want_lists"]:
        lines.append(
            'No want-lists yet: stratmax wantlist targets tier1 --team "Team Vitality" --map nuke --per-team 5'
        )
    lines += [f"note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


@wantlist_app.command("targets")
def wantlist_targets(
    preset: Annotated[str, typer.Argument(help="Preset id, e.g. tier1")],
    team: Annotated[list[str] | None, typer.Option(help="Team name as in their demos; repeatable")] = None,
    map_name: Annotated[list[str] | None, typer.Option("--map", help="Map; repeatable")] = None,
    per_team: Annotated[int | None, typer.Option(help="How many recent maps per team per map")] = None,
    add: Annotated[bool, typer.Option("--add", help="Add to the current targets instead of replacing them")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Set which teams and maps a preset should collect, and how many recent maps of each."""
    from stratmax.services.wantlist import set_targets

    res = _wl_call(set_targets, _app(), preset, team, map_name, per_team, add)
    _out(
        res,
        as_json,
        f"{preset}: {', '.join(res['teams']) or '-'} on {', '.join(res['maps']) or '-'}, "
        f"{res['per_team_per_map']} each",
    )


@wantlist_app.command("add")
def wantlist_add(
    url: Annotated[str, typer.Argument(help="HLTV match page you plan to download")],
    preset: Annotated[str, typer.Option(help="Preset it belongs to")] = "tier1",
    map_name: MapOpt = None,
    note: Annotated[str | None, typer.Option(help="Why you want it")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Put an HLTV match page on the checklist (it is ticked off when its demo arrives)."""
    from stratmax.services.wantlist import add_item

    res = _wl_call(add_item, _app(), preset, url, map_name, note)
    _out(res, as_json, f"[{res['item_id']}] " + ("added: " if res["added"] else "already listed: ") + res["url"])


@wantlist_app.command("mark")
def wantlist_mark(
    item: Annotated[int, typer.Argument(help="Checklist number")],
    status: Annotated[str, typer.Argument(help="wanted, got or skipped")],
    as_json: JsonOpt = False,
) -> None:
    """Mark a checklist entry by hand (e.g. skipped when the demo isn't available)."""
    from stratmax.services.wantlist import set_item_status

    res = _wl_call(set_item_status, _app(), item, status)
    _out(res, as_json, f"[{res['item_id']}] {res['status']}")


@app.command("refresh")
def refresh_cmd(
    preset: Annotated[str | None, typer.Option(help="Only this preset")] = None, as_json: JsonOpt = False
) -> None:
    """Benchmark data check: new since last time, ageing out, archived (not counted) and missing per preset."""
    from stratmax.services.wantlist import refresh

    res = _wl_call(refresh, _app(), preset)
    lines = ["Benchmark refresh:"]
    for p in res["presets"]:
        lines.append(
            f"  {p['preset']:<22} counted {p['counted']}, new {len(p['new_since_last_refresh'])}, ageing out "
            f"{len(p['ageing_out_soon'])}, archived {len(p['archived'])}, missing {p['missing_maps']}"
        )
        lines += [f"      archived {a['match_id']} {a['map']}: {a['why']}" for a in p["archived"]]
    if res["needs_reingest"]:
        lines.append(f"  {len(res['needs_reingest'])} match(es) need `stratmax reingest` after an update")
    lines += [f"  note: {n}" for n in res["notes"]]
    _out(res, as_json, "\n".join(lines))


def _m_wantlist() -> None:
    _run(wantlist_show, _NoSub(), preset=None, as_json=False)
    what = (_ask("t = set targets, a = add an HLTV link, s = skip a checklist entry, Enter = back: ") or "").lower()
    if what == "t":
        p = _ask("Preset (Enter for tier1): ") or "tier1"
        teams = _ask("Teams, comma separated (as their names appear in demos): ") or ""
        maps = _ask("Maps, comma separated (e.g. nuke, mirage, ancient): ") or ""
        n = _ask("Maps per team per map (Enter for 5): ") or "5"
        _run(
            wantlist_targets,
            p,
            team=[x.strip() for x in teams.split(",") if x.strip()],
            map_name=[x.strip() for x in maps.split(",") if x.strip()],
            per_team=int(n) if n.isdigit() else 5,
            add=False,
            as_json=False,
        )
    elif what == "a":
        url = _ask("HLTV match page link: ")
        if url:
            _run(
                wantlist_add,
                url,
                preset=_ask("Preset (Enter for tier1): ") or "tier1",
                map_name=None,
                note=None,
                as_json=False,
            )
    elif what == "s":
        n = _ask("Checklist number: ")
        if n and n.isdigit():
            _run(wantlist_mark, int(n), "skipped", as_json=False)


def _m_movement() -> None:
    who = _ask("Player name (or steamid): ")
    m = _ask("Map (e.g. nuke): ") if who else None
    if who and m:
        _run(movement_cmd, who, map_name=m, side=None, match_type=None, scope=None, as_json=False)


def _m_jumps() -> None:
    who = _ask("Player name (or steamid): ")
    m = _ask("Map (e.g. nuke): ") if who else None
    if who and m:
        _run(jumps_stats, who, map_name=m, spot=None, as_json=False)


def _m_jumps_discover() -> None:
    m = _ask("Map to draft jump spots for (e.g. nuke): ")
    if m:
        _run(jumps_discover, m, as_json=False)


def _notes_menu() -> None:
    _run(notes_list, _NoSub(), player=None, category=None, as_json=False)
    what = (_ask("a = add a note, e = edit, d = delete, Enter = back: ") or "").lower()
    if what == "a":
        who = _ask("Player name or steamid: ")
        cat = _ask("Category (vision, mental, role, comms, hardware, other): ") if who else None
        text = _ask("Note text: ") if cat else None
        if who and cat and text:
            fld = _ask("Details as name=value, comma separated (e.g. colorblind_type=deuteranopia; Enter for none): ")
            share = (_ask("May Claude see this note? (y/n, Enter = yes): ") or "y").lower().startswith("y")
            _run(
                notes_add,
                who,
                cat,
                text,
                field=[x.strip() for x in fld.split(",") if x.strip()] if fld else None,
                on=None,
                author=None,
                private=not share,
                no_share=not share,
                as_json=False,
            )
    elif what == "e":
        nid = _ask("Note id: ")
        if nid:
            text = _ask("New text (Enter to keep): ") or None
            share = _ask("May Claude see it? (y/n, Enter to keep): ") or ""
            flag = None if not share else share.lower().startswith("y")
            _run(
                notes_edit,
                nid,
                text=text,
                category=None,
                field=None,
                on=None,
                private=None if flag is None else not flag,
                share=flag,
                as_json=False,
            )
    elif what == "d":
        nid = _ask("Note id: ")
        if nid and (_ask(f"Delete {nid}? (y/n): ") or "").lower().startswith("y"):
            _run(notes_delete, nid, yes=True, as_json=False)


@app.command("connect-claude")
def connect_claude(
    print_only: Annotated[
        bool, typer.Option("--print-only", help="Only show the commands and settings; change nothing")
    ] = False,
) -> None:
    """Connect StratMax to Claude Code so Claude can ask it questions (adds an MCP server to Claude Code)."""
    from stratmax.mcp_server import setup

    s = load_settings()
    cmd = setup.launch_command(s.project_root)
    shown = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    typer.echo("StratMax's AI connection starts with:\n  " + shown)
    typer.echo(
        "\nFor Claude Desktop, put this in %APPDATA%\\Claude\\claude_desktop_config.json:\n"
        + setup.desktop_config_text(s.project_root)
    )
    if print_only:
        return
    ok, msg = setup.connect_claude_code(s.project_root)
    typer.echo("\n" + msg)
    if ok:
        typer.echo(
            'Restart Claude Code, then ask it e.g. "Using StratMax, how did Foxtrot play CT on Nuke?". '
            "Inside Claude Code, /mcp shows whether StratMax is connected."
        )
    else:
        raise typer.Exit(1)


@app.command("ask")
def ask(
    question: Annotated[str, typer.Argument(help="Your question, in quotes")],
    provider: Annotated[
        str | None, typer.Option("--provider", "-p", help="An AI from config/ai.yaml, e.g. claude_api or ollama")
    ] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="A model of that AI")] = None,
) -> None:
    """Ask StratMax a question through an AI (Phase 10): it answers from StratMax's tools, with the cost shown."""
    from stratmax.chat import service as AI
    from stratmax.chat.providers import ProviderError

    chat, _jobs = AI.chat(_app())

    def show(e: dict) -> None:
        if e.get("type") == "tool":
            typer.echo(f"  (looking at: {e['name']})", err=True)

    try:
        res = chat.ask(question, provider, model, on_event=show)
    except ProviderError as exc:
        typer.echo(f"Could not ask: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(res["text"])
    typer.echo(f"\n[{res['provider_label']} · {res['model']} · {res['cost_note']} · {len(res['tool_calls'])} tools]")
    if res["stopped"]:
        typer.echo(f"[{res['stopped']}]")


@app.command("map-files")
def map_files() -> None:
    """Download the map files (radars, map data, nav meshes) if this computer has none yet (needs internet once)."""
    from stratmax.services.maps import ensure_map_files

    res = ensure_map_files()
    typer.echo(
        "map files downloaded" if res["downloaded"] else f"map files already here ({', '.join(res['versions'])})"
    )


@app.command("glossary")
def glossary_cmd(
    term: Annotated[str | None, typer.Argument(help="A word to look up, e.g. kast")] = None, as_json: JsonOpt = False
) -> None:
    """What every metric, buy type, zone term and confidence level means."""
    from stratmax.glossary import lookup

    res = lookup(term)
    lines = []
    for section, entries in res.items():
        lines.append(f"{section}:")
        lines += [f"  {k}: {' '.join(str(v).split())}" for k, v in entries.items()]
    _out(res, as_json, "\n".join(lines) or f"nothing in the glossary matches {term!r}")


def _setup_checks(s) -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = [("config", True, str(s.config_dir))]
    a = services.App(s)
    try:
        version = catalog.migrate(a.layout, a.timeout)
        with catalog.read(a.layout, a.timeout) as con:
            n = con.execute("SELECT count(*) FROM matches").fetchone()[0]
        checks.append(("database", True, f"{a.layout.catalog} (schema {version}, {n} matches)"))
    except DatabaseBusy as exc:
        checks.append(("database", False, str(exc)))
    tool = s.extraction.rar_tool if s.extraction.rar_tool != "auto" else default_rar_tool()
    checks.append(("rar tool", bool(tool) and Path(tool).exists(), tool or "not found"))
    for p in s.inbox.paths:
        hint = (
            ""
            if p.is_dir()
            else " (folder does not exist yet: create it, or pick another with menu 1.4 / `stratmax inbox set`)"
        )
        checks.append(("inbox", p.is_dir(), str(p) + hint))
    synced = any(k in str(s.data_dir).lower() for k in ("onedrive", "dropbox", "google drive"))
    checks.append(("data folder not cloud-synced", not synced, str(s.data_dir)))
    return checks


def _checks_text(checks: list[tuple[str, bool, str]], indent: str = "") -> str:
    return "\n".join(f"{indent}{'ok     ' if ok else 'PROBLEM'} {name}: {detail}" for name, ok, detail in checks)


@app.callback(invoke_without_command=True)
def home(ctx: typer.Context) -> None:
    """StratMax: CS2 demo analysis. Run without a command for an overview."""
    if ctx.invoked_subcommand is not None:
        return
    a = _app()
    lines = [
        "StratMax - CS2 demo analysis (Phase 1b: player stats, timings and habits; more analysis in later phases)",
        "",
        "Setup:",
    ]
    lines.append(_checks_text(_setup_checks(a.settings), "  "))
    try:
        res = services.demos_list(a, limit=10)
        lines += ["", f"Stored matches: {res['total']}" + (" (newest 10)" if res["total"] > 10 else "")]
        for m in res["items"]:
            lines.append(
                f"  {m['match_id']}  {m['map']:<11} {m['match_type']:<8} "
                f"{m['team_a'] or 'A'} {m['score_a']}-{m['score_b']} {m['team_b'] or 'B'}"
            )
        if not res["items"]:
            lines.append("  none yet - add one with `stratmax ingest <file>`")
    except DatabaseBusy as exc:
        lines += ["", f"Stored matches: unavailable ({exc})"]
    lines += [
        "",
        "The same things work as commands too, e.g. `stratmax ingest <file>` or `stratmax --help`.",
    ]
    typer.echo("\n".join(lines))
    _menu()


MENU = """
What would you like to do?
  1  Demos and inbox      add demos, take downloads, list and tag matches, inbox folder
  2  Players              stats, profiles, comparisons, pressure report, vision check
  3  Teams                your matches and roster, team profiles and habits, notes
  4  Rounds and maps      look at a round, draw a map's named areas
  5  Setup and help       check the setup and the money data, glossary, connect Claude
  q  Quit
Type a number to open a category, or jump straight to an option with e.g. 2.3"""


def _ask(prompt: str) -> str | None:
    """One line of input; None when nothing can be typed (closed input, Ctrl+C) so the program ends cleanly."""
    try:
        return input(prompt).strip()
    except EOFError, KeyboardInterrupt:
        return None


def _clean_path(text: str) -> Path:
    # Dragging a file into a Windows console pastes its path, often in quotes.
    return Path(text.strip().strip('"').strip("'"))


def _run(fn, *args, **kwargs) -> None:
    """Run a command from the menu; show problems as messages instead of closing the window."""
    try:
        fn(*args, **kwargs)
    except typer.Exit:
        pass
    except typer.BadParameter as exc:
        typer.echo(f"Problem: {exc.message}")
    except DatabaseBusy as exc:
        typer.echo(str(exc))
    except Exception as exc:  # keep the menu alive; details go to the log
        logging.getLogger("stratmax").exception("menu action failed")
        typer.echo(f"Something went wrong: {exc}")


class _NoSub:
    """Stand-in for typer.Context when the menu calls a group callback directly."""

    invoked_subcommand = None


# --- menu actions (one small function per option) --------------------------------------------------------------------


def _m_add_demo() -> None:
    text = _ask("Path of the demo, archive or folder (type it or drag it here): ")
    if not text:
        return
    path = _clean_path(text)
    mtype = _ask("Match type (official/scrim/pug/practice/trial, Enter to skip): ") or None
    scope = None
    found = services.core.benchmark_preset_for(_app(), path)
    if found:
        typer.echo(f"This is the benchmark folder for {found}: the demos will count for that benchmark.")
    else:
        from stratmax.benchmarks.presets import load_presets

        ids = ", ".join(load_presets(_app().settings.config_dir))
        preset = _ask(f"Benchmark demos? Type the preset ({ids}); Enter if they are not benchmarks: ")
        if preset:
            scope = [f"benchmark:{preset.strip()}"]
    _run(ingest, [path], scope=scope, match_type=mtype, as_json=False)


def _m_list_matches() -> None:
    _run(demos_list, map_name=None, scope=None, match_type=None, limit=50, offset=0, as_json=False)


def _m_show_match() -> None:
    ref = _ask("Match id (the first few characters are enough): ")
    if ref:
        _run(demos_show, ref, as_json=False)


def _m_buys() -> None:
    ref = _ask("Match id (the first few characters are enough): ")
    if ref:
        exp = _ask("Also write a CSV to check in Excel? (y/n): ")
        _run(economy_buys, ref, export=bool(exp and exp.lower().startswith("y")), as_json=False)


def _m_decisions() -> None:
    who = _ask("Team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(economy_decisions, who, map_name=m, side=None, match_type=None, scope=None, as_json=False)


def _m_econ_player() -> None:
    who = _ask("Player name (or steamid): ")
    if who:
        m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
        _run(economy_player, who, map_name=m, side=None, round_type=None, scope=None, as_json=False)


def _m_econ_team() -> None:
    who = _ask("Team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(economy_report_cmd, who, map_name=m, side=None, match_type=None, scope=None, as_json=False)
    _run(economy_habits, who, map_name=m, side=None, match_type=None, scope=None, as_json=False)


def _m_match_type() -> None:
    text = _ask("Match ids, separated by spaces (or 'unknown' for every match without a type): ")
    if not text:
        return
    try:
        picked = services.core.pick_matches(_app(), text.replace(",", " ").split())
    except services.core.NotFound as exc:
        typer.echo(f"Problem: {exc}")
        return
    except DatabaseBusy as exc:
        typer.echo(str(exc))
        return
    if not picked:
        typer.echo("No matches picked (no match is still of type unknown).")
        return
    typer.echo(f"{len(picked)} match(es):")
    for m in picked:
        typer.echo(f"  {m['match_id']}  {m['map']:<12} {m['played_at'] or '':<16}  {m['teams']}  ({m['match_type']})")
    mtype = _ask("Type for all of these (official/scrim/pug/practice/trial/unknown; Enter to cancel): ")
    if mtype:
        _run(match_type_set, [m["match_id"] for m in picked], mtype, as_json=False)


def _m_prospects() -> None:
    _run(prospects_list, as_json=False)
    what = (_ask("a = add or update, r = remove, Enter = back: ") or "").lower()
    if what == "a":
        who = _ask("Player name (or steamid): ")
        if who:
            role = _ask("Role considered (entry, second, support, awp, lurker, anchor, rotator, igl; Enter to skip): ")
            slot = _ask("Slot considered, e.g. B anchor on Inferno (Enter to skip): ")
            why = _ask("Reason, gameplay only (Enter to skip): ")
            _run(prospects_add, who, reason=why or None, role=role or None, slot=slot or None, as_json=False)
    elif what == "r":
        who = _ask("Player name (or steamid): ")
        if who:
            _run(prospects_remove, who, as_json=False)


def _m_fit() -> None:
    who = _ask("Watched player's name (or steamid): ")
    if who:
        rep = _ask("Which of your players would they replace? (Enter for none): ") or None
        _run(prospects_fit, who, replacing=rep, map_name=None, as_json=False)


def _m_trial() -> None:
    who = _ask("Watched player's name (or steamid): ")
    if who:
        rep = _ask("Which of your players would they replace? (Enter for none): ") or None
        _run(prospects_trial, who, replacing=rep, map_name=None, as_json=False)


def _m_shared() -> None:
    who = _ask("Player name (or steamid): ")
    if who:
        m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
        _run(prospects_shared, who, map_name=m, as_json=False)


def _m_faceit() -> None:
    from stratmax.services import faceit

    _run(faceit_status, as_json=False)
    if faceit.api_key() and (_ask("Check the connection now (one request)? (y/n): ") or "").lower().startswith("y"):
        _run(faceit_check, None, as_json=False)


def _m_tag_matches() -> None:
    text = _ask("Match ids, separated by spaces: ")
    if not text:
        return
    scope = (_ask("Tag (benchmark, opponent, prospect, trial, my_team): ") or "").strip().lower()
    if not scope:
        return
    preset = ""
    if scope == "benchmark":
        preset = _ask("Preset (e.g. esea-advanced-na, esea-main-na, tier1): ") or ""
    _run(scope_add, text.replace(",", " ").split(), scope, preset=preset.strip(), as_json=False)


def _player_opts(need_map: bool = False) -> dict | None:
    map_name = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    if need_map and not map_name:
        typer.echo("This is per map; please give a map, e.g. nuke.")
        return None
    side = _ask("Side (T or CT; Enter for both): ") or None
    return dict(map_name=map_name, side=side, round_type=None, match_type=None, match=None, scope=None, as_json=False)


def _m_stats() -> None:
    who = _ask("Player name (or steamid): ")
    opts = _player_opts() if who else None
    if opts:
        _run(stats_cmd, who, **opts)


def _m_profile() -> None:
    who = _ask("Player name (or steamid): ")
    opts = _player_opts(need_map=True) if who else None
    if opts:
        _run(profile, who, **opts)
        _run(timings_cmd, who, **opts)


def _m_compare() -> None:
    who = _ask("First player: ")
    other = _ask("Second player: ") if who else None
    opts = _player_opts() if who and other else None
    if opts:
        _run(compare_cmd, who, other, **opts)


def _m_pressure(default_player: str | None = None) -> None:
    who = default_player or _ask("Player (Enter for your whole team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(pressure_cmd, who, map_name=m, side=None, match_type=None, scope=None, as_json=False)


def _m_vision() -> None:
    who = _ask("Player name: ")
    m = _ask("Map (e.g. nuke): ") if who else None
    if who and m:
        zone = _ask("Zone to list fights for (Enter for all zones): ") or None
        _run(vision_cmd, who, map_name=m, side=None, match_type=None, zone=zone, as_json=False)


def _m_my_team() -> None:
    _run(my_matches_cmd, map_name=None, match_type=None, as_json=False)
    _run(roster_show, _NoSub(), on=None, as_json=False)


def _m_team_profile() -> None:
    who = _ask("Team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke; Enter for all maps): ") or None
    _run(
        team_cmd, who, map_name=m, side=None, round_type=None, match_type=None, scope=None, lineup="all", as_json=False
    )


def _m_habits() -> None:
    who = _ask("Team (Enter for your team): ") or "my team"
    m = _ask("Map (e.g. nuke): ")
    if m:
        _run(
            habits_cmd,
            who,
            map_name=m,
            side=None,
            round_type=None,
            match_type=None,
            scope=None,
            lineup="all",
            as_json=False,
        )


def _m_roster_change() -> None:
    who = _ask("Player name or steamid: ")
    st = _ask("New status (active, stand-in, benched, former, trial, prospect): ") if who else None
    if who and st:
        _run(
            roster_set,
            who,
            st,
            role=_ask("Role (Enter to skip): ") or None,
            start=_ask("From date YYYY-MM-DD (Enter = today): ") or None,
            end=None,
            note=None,
            as_json=False,
        )


def _m_round() -> None:
    ref = _ask("Match id (the first few characters are enough): ")
    rn = _ask("Round number: ") if ref else None
    if ref and rn and rn.isdigit():
        _run(replay_timeline, ref, int(rn), as_json=False)
        when = _ask("Show positions at which clock time (e.g. 1:30; Enter to skip): ")
        if when:
            _run(replay_frame_cmd, ref, int(rn), at=None, clock=when, as_json=False)


def _m_zones_picture() -> None:
    m = _ask("Map (e.g. nuke): ")
    if m:
        _run(zones_picture_cmd, m, out=None, as_json=False)


def _m_connect() -> None:
    ans = _ask("This adds StratMax to Claude Code's list of tools for your Windows user. Go ahead? (y/n): ")
    if ans and ans.lower().startswith("y"):
        _run(connect_claude, print_only=False)


def _m_glossary() -> None:
    _run(glossary_cmd, _ask("Word to look up (Enter for everything): ") or None, as_json=False)


# (title, [(label, action), ...]); the numbers shown are the positions in these lists
MENU_CATEGORIES: list[tuple[str, list[tuple[str, Callable[[], None]]]]] = [
    (
        "Demos and inbox",
        [
            ("Add a demo, archive or folder", _m_add_demo),
            ("Take new downloads from the inbox folder (once)", lambda: _run(ingest_inbox, as_json=False)),
            ("Keep watching the inbox folder (Ctrl+C to stop)", lambda: _run(watch)),
            ("Inbox folders (your team, benchmark folders) and match type for new downloads", lambda: _inbox_menu()),
            ("List stored matches", _m_list_matches),
            ("Show one match", _m_show_match),
            ("Set match types (official, scrim, pug, practice, trial; several at once)", _m_match_type),
            ("Want-list: benchmark demos to download by hand", _m_wantlist),
            (
                "Refresh: benchmark data new, ageing out, archived, missing",
                lambda: _run(refresh_cmd, preset=None, as_json=False),
            ),
            ("Tag matches: benchmark preset, opponent, prospect, trial (several at once)", _m_tag_matches),
        ],
    ),
    (
        "Players",
        [
            (
                "List players",
                lambda: _run(players, map_name=None, scope=None, match_type=None, as_json=False),
            ),
            ("Player stats", _m_stats),
            ("Player profile (positions, utility, timings)", _m_profile),
            ("Compare two players", _m_compare),
            ("Pressure report (after lost rounds, match point, failed buys, clutches)", _m_pressure),
            ("Vision check (fights by area, low-contrast spots)", _m_vision),
            ("Positioning: duels by area, best and worst spots", _m_positioning),
            ("Every duel in one area (player or team)", _m_zone_duels),
            ("Movement (time to position, counter-strafing, peeks, sound, routes)", _m_movement),
            ("Jump stats at the known jump spots", _m_jumps),
            ("Mistake log (moments to watch back in CS2)", _m_mistakes),
            ("Grades against the divisions and tier 1", _m_tier),
            ("Gap report: furthest behind the target division", _m_gaps),
            ("Player buys: which loadouts pay off (low money and full buys)", _m_econ_player),
            ("Watchlist: players you are considering (list, add, remove)", _m_prospects),
            ("Shared history: how a player and your players played together", _m_shared),
            ("Fit report: how a watched player would fit your lineup", _m_fit),
            ("Trial report: trial matches against your usual lineup and the fit report", _m_trial),
        ],
    ),
    (
        "Teams",
        [
            ("My team's matches and roster", _m_my_team),
            ("Team profile (your team or another team)", _m_team_profile),
            ("Team habits (setups, stacks, site split, executes, retakes)", _m_habits),
            ("Team notes (private: view, add, edit, delete)", lambda: _notes_menu()),
            ("Record a roster change", _m_roster_change),
            ("Pressure report for the whole team", lambda: _m_pressure("my team")),
            ("Buy types of every round in a match (both teams)", _m_buys),
            ("Buy decisions: force or save, what it cost, failed buys", _m_decisions),
            ("Economy report and habits (your team or an opponent)", _m_econ_team),
        ],
    ),
    (
        "Rounds and maps",
        [
            ("Look at a round (what happened, and where everyone was)", _m_round),
            ("Draw a map's named areas (zones picture)", _m_zones_picture),
            ("Draft a map's jump spots from the demos (for you to name)", _m_jumps_discover),
            ("Name a map's jump spots (numbered on the map picture)", _m_jumps_name),
            ("Watch a match's flagged moments in CS2 (copies it into CS2)", _m_export),
            ("Review page: replays, heatmaps, overlay, map editor (Ctrl+C stops)", lambda: _run(review_serve)),
        ],
    ),
    (
        "Setup and help",
        [
            ("Check the setup", lambda: _run(doctor, as_json=False)),
            ("What does a number mean? (glossary)", _m_glossary),
            ("Connect StratMax to Claude Code (so Claude can ask it questions)", _m_connect),
            ("Benchmark presets (tier 1, ESEA divisions)", _m_presets),
            ("Check every match's money against the economy rules", lambda: _run(economy_recheck, None, as_json=False)),
            ("FACEIT connection (status, live check)", _m_faceit),
        ],
    ),
]

QUIT = ("q", "quit", "exit")
NO_KEYBOARD = (
    "\nNo keyboard input is available here, so the menu cannot wait for a choice. "
    "Double-click StratMax.bat in the project folder to use the menu."
)


def _category_text(n: int) -> str:
    title, items = MENU_CATEGORIES[n - 1]
    lines = [f"\n{title}:"]
    lines += [f" {n}.{i:<2} {label}" for i, (label, _) in enumerate(items, start=1)]
    lines += ["  b   Back to the main menu", "  q   Quit"]
    return "\n".join(lines)


def _run_option(cat: int, opt: str) -> bool:
    """Run option `opt` of category `cat`; False if there is no such option."""
    items = MENU_CATEGORIES[cat - 1][1]
    if not opt.isdigit() or not 1 <= int(opt) <= len(items):
        return False
    items[int(opt) - 1][1]()
    return True


def _category(cat: int) -> bool:
    """Show one category until the owner goes back. Returns True when the owner quits."""
    while True:
        typer.echo(_category_text(cat))
        choice = _ask("> ")
        if choice is None:
            typer.echo(NO_KEYBOARD)
            return True
        c = choice.lower()
        if c in QUIT:
            return True
        if c in ("", "b", "back"):
            return False
        opt = c.split(".", 1)[1] if c.startswith(f"{cat}.") else c
        if not _run_option(cat, opt):
            typer.echo(f"Please type an option number from the list, b to go back or q to quit (got {choice!r}).")


def _menu() -> None:
    while True:
        typer.echo(MENU)
        choice = _ask("> ")
        if choice is None:
            typer.echo(NO_KEYBOARD)
            return
        c = choice.lower()
        if c in QUIT:
            typer.echo("Bye.")
            return
        cat_s, _, opt = c.partition(".")
        if cat_s.isdigit() and 1 <= int(cat_s) <= len(MENU_CATEGORIES):
            cat = int(cat_s)
            if opt:
                if not _run_option(cat, opt):
                    typer.echo(f"Category {cat} has no option {opt!r}.")
                    continue
                if _category(cat):  # stay in that category after a shortcut
                    typer.echo("Bye.")
                    return
                continue
            if _category(cat):
                typer.echo("Bye.")
                return
            continue
        typer.echo(
            f"Please type a category number (1-{len(MENU_CATEGORIES)}), e.g. 2.3, or q to quit (got {choice!r})."
        )


@app.command()
def doctor(as_json: JsonOpt = False) -> None:
    """Check the setup: config, data folder, database, archive tool and inbox folders."""
    try:
        s = load_settings()
    except ConfigError as exc:
        _out([("config", False, str(exc))], as_json, f"config: PROBLEM\n  {exc}")
        raise typer.Exit(2) from exc
    checks = _setup_checks(s)
    _out([dict(check=c, ok=o, detail=d) for c, o, d in checks], as_json, _checks_text(checks))


def _stdin_is_keyboard() -> bool:
    """True when input comes from a real console. On Windows isatty() is also True for the NUL device, which is
    what launchers often give, so the console mode is checked instead."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
        if os.name != "nt":
            return True
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except AttributeError, ValueError, OSError:
        return False


def _open_own_window() -> int | None:
    """On Windows, when started without a keyboard (e.g. by a launcher that captures output), reopen StratMax in a
    new console window the person can type into, and wait until that window is closed.

    Returns the window's exit code, or None when this does not apply. Set STRATMAX_NO_NEW_WINDOW=1 to turn it off.
    """
    if os.name != "nt" or len(sys.argv) > 1 or _stdin_is_keyboard():
        return None
    if os.environ.get("STRATMAX_NO_NEW_WINDOW") or os.environ.get("STRATMAX_IN_OWN_WINDOW"):
        return None
    env = {**os.environ, "STRATMAX_IN_OWN_WINDOW": "1"}
    cmd = [sys.executable, "-X", "utf8", "-m", "stratmax"]
    flags = subprocess.CREATE_NEW_CONSOLE
    try:
        proc = subprocess.Popen(
            cmd,
            env=env,
            creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
            stdin=None,
            stdout=None,
            stderr=None,
            close_fds=True,
        )
    except OSError:  # the launcher's job does not allow breaking away; a plain new window still works
        try:
            proc = subprocess.Popen(cmd, env=env, creationflags=flags, close_fds=True)
        except OSError:
            return None
    print("StratMax opened in its own window, titled StratMax. Use the menu there.", flush=True)
    print("This one waits until you close it.", flush=True)
    return proc.wait()


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    code = _open_own_window()
    if code is not None:
        print("StratMax window closed.", flush=True)
        sys.exit(code)
    if os.environ.get("STRATMAX_IN_OWN_WINDOW") and os.name == "nt":
        os.system("title StratMax")  # noqa: S605, S607 - fixed command, sets the console window title
    try:
        app()
    except DatabaseBusy as exc:
        typer.echo(str(exc), err=True)
        sys.exit(3)


if __name__ == "__main__":
    main()
