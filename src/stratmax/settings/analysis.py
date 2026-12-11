"""config/analysis.yaml and config/buy_types.yaml as typed settings."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from stratmax.settings.loader import ConfigError, read_yaml


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Thresholds(_S):
    insufficient_below: int
    low_below: int
    medium_below: int

    def level(self, n: int) -> str:
        if n < self.insufficient_below:
            return "insufficient"
        if n < self.low_below:
            return "low"
        if n < self.medium_below:
            return "medium"
        return "high"


class Confidence(_S):
    rounds: Thresholds
    events: Thresholds
    timings: Thresholds


class Rating(_S):
    kast: float
    kpr: float
    dpr: float
    impact: float
    adr: float
    const: float
    impact_kpr: float
    impact_apr: float
    impact_const: float


class Timings(_S):
    sample_every_ticks: int = 16
    setup_seconds: float = 20


class Tendencies(_S):
    entry_from: float = 0.25
    support_below: float = 0.12


class Pressure(_S):
    observe_differences: dict[str, float] = {}
    default_max_rounds: int = 24
    default_ot_max_rounds: int = 6


class Duels(_S):
    gap_s: float = 3.0
    trade_range: float = 1200.0
    alone_range: float = 800.0
    lookback_s: float = 2.0
    moving_speed: float = 110.0
    low_health: int = 50
    min_duels_for_spot: int = 5


class Movement(_S):
    jump_vz: float = 200.0
    spot_radius: float = 80.0
    spot_heading_tol: float = 45.0
    spot_gain_tol: float = 16.0
    retry_s: float = 3.0
    min_climbs: int = 6
    late_margin_s: float = 5.0
    loud_speed: float = 150.0
    hear_range: float = 1100.0
    found_s: float = 5.0
    utility_near: float = 350.0


class SharedHistory(_S):
    trade_window_s: float = 5.25
    team_flash_min_s: float = 1.0


class Fit(_S):
    entry_from: float = 0.25
    second_trade_kills: float = 0.18
    support_opening_below: float = 0.15
    support_flashes: float = 0.8
    awp_share: float = 0.25
    lurker_alone: float = 0.5
    anchor_area: float = 0.6
    rotator_area: float = 0.4
    conflict_overlap: float = 0.5
    open_zone_from: float = 0.2
    open_zone_others_below: float = 0.1
    min_match_rounds: int = 12


class Review(_S):
    heatmap_every_s: float = 1.0
    hold_speed: float = 40.0
    heatmap_cell_px: int = 8
    overlay_every_s: float = 0.5
    overlay_max_rounds: int = 30
    app_close_grace_s: float = 10.0
    app_first_page_s: float = 120.0
    utility_throw_tolerance: float = 120.0
    utility_land_tolerance: float = 150.0
    utility_max_throws: int = 3000


class Leaderboard(_S):
    min_rounds: int = 60


class MatchReport(_S):
    upset_ratio: float = 0.6
    streak_min: int = 3


class Tactics(_S):
    times: list[float] = [10.0, 20.0, 30.0]
    position_cap: float = 1200.0
    utility_cap: float = 600.0
    threshold: float = 0.40
    by_site: bool = True
    min_rounds: int = 3
    max_rounds: int = 300


class AnalysisSettings(_S):
    confidence: Confidence
    rating: Rating
    timings: Timings
    tendencies: Tendencies
    pressure: Pressure = Pressure()
    duels: Duels = Duels()
    movement: Movement = Movement()
    shared_history: SharedHistory = SharedHistory()
    fit: Fit = Fit()
    review: Review = Review()
    leaderboard: Leaderboard = Leaderboard()
    match_report: MatchReport = MatchReport()
    tactics: Tactics = Tactics()


class SimpleBuyTypes(_S):
    pistol_rounds: str = "first_of_each_regulation_half"
    eco_below: int = 5000
    full_from: int = 20000


class FullBuyTypes(_S):
    bonus_rounds_after_pistol_win: int = 1
    full_buy_from: int = 4000
    full_eco_spent_below: int = 400
    force_left_max: int = 1000
    semi_eco_below: int = 2000
    player_bought_from: int = 3000
    player_saved_spent_below: int = 400
    player_saved_left_from: int = 2000


class BuyTypes(_S):
    simple: SimpleBuyTypes
    full: FullBuyTypes = FullBuyTypes()


def _load(model: type[_S], path: Path) -> _S:
    try:
        return model.model_validate(read_yaml(path))
    except ValidationError as exc:
        lines = [f"  {'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        raise ConfigError(f"{path} has invalid settings:\n" + "\n".join(lines)) from exc


def load_analysis(config_dir: Path) -> AnalysisSettings:
    return _load(AnalysisSettings, config_dir / "analysis.yaml")


class VetoStep(_S):
    who: str  # first / second: the team that bans first, or the other
    action: str  # ban / pick


class Veto(_S):
    """config/veto.yaml (Phase 14, D-143): veto sequences, the default map pool and how maps are scored."""

    pool_checked: str = ""
    default_pool: list[str] = ["de_dust2", "de_mirage", "de_nuke", "de_ancient", "de_inferno", "de_anubis", "de_cache"]
    formats: dict[str, list[VetoStep]] = {
        "bo1": [VetoStep(who=w, action="ban") for w in ("first", "second") * 3],
        "bo3": [
            VetoStep(who=w, action=a)
            for w, a in (
                ("first", "ban"),
                ("second", "ban"),
                ("first", "pick"),
                ("second", "pick"),
                ("first", "ban"),
                ("second", "ban"),
            )
        ],
    }
    prior_rounds: float = 40.0
    prior_matches: float = 6.0
    faceit_scale: float = 0.35
    pool_bonus: float = 0.02
    thin_rounds: int = 24
    thin_penalty: float = 0.03
    their_demo_min_rounds: int = 24
    their_pick_min_matches: int = 2


def load_veto(config_dir: Path) -> Veto:
    """config/veto.yaml; the defaults when the file is missing (an installed copy made before Phase 14)."""
    path = config_dir / "veto.yaml"
    return _load(Veto, path) if path.is_file() else Veto()


def load_buy_types(config_dir: Path) -> BuyTypes:
    return _load(BuyTypes, config_dir / "buy_types.yaml")
