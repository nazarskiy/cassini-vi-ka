"""Tunable thresholds for track segmentation and manoeuvre features (T04)."""

from __future__ import annotations

from dataclasses import dataclass, fields


@dataclass(frozen=True)
class TrackConfig:
    # --- context and cleaning
    r_context_km: float = 50.0  # only rows within this horizontal distance are used
    baro_offset_ft: float = 0.0  # pressure altitude of the field minus its elevation
    max_speed_kt: float = 750.0  # implied-speed jump filter
    # --- segmentation
    gap_split_s: float = 60.0  # new segment if the gap to the previous row exceeds this
    gap_split_low_s: float = 240.0  # larger tolerance when both rows are "low and near"
    low_near_km: float = 15.0  # must be >= r_far_km
    low_near_agl_ft: float = 3500.0  # must be >= far_agl_ft
    # --- heading
    min_step_s: float = 3.0
    max_step_s: float = 45.0
    min_step_m: float = 100.0
    max_turn_rate_dps: float = 10.0
    # --- movements
    r_near_km: float = 6.0
    near_agl_ft: float = 1500.0
    r_far_km: float = 15.0
    far_agl_ft: float = 3500.0
    approach_lookback_s: float = 300.0
    min_descent_ft: float = 800.0
    min_climb_ft: float = 800.0
    min_points: int = 3
    overflight_km: float = 30.0
    # --- holds (T04b)
    hold_window_s: float = 480.0
    hold_min_turn_deg: float = 360.0
    hold_min_agl_ft: float = 2000.0
    hold_max_agl_ft: float = 15000.0
    hold_max_extent_km: float = 25.0
    hold_max_r_km: float = 35.0
    hold_min_points: int = 12
    hold_merge_s: float = 120.0
    # --- go-arounds (T04b)
    ga_floor_agl_ft: float = 1500.0
    ga_max_dist_km: float = 8.0
    ga_lookback_s: float = 300.0
    ga_min_descent_ft: float = 800.0
    ga_min_inbound_km: float = 3.0
    ga_climb_window_s: float = 240.0
    ga_min_climb_ft: float = 1000.0
    ga_half_window_s: float = 60.0
    ga_merge_s: float = 120.0
    # --- diversions (T04b)
    div_approach_km: float = 30.0
    div_max_agl_ft: float = 8000.0
    div_lookback_s: float = 600.0
    div_min_descent_ft: float = 1500.0
    div_min_inbound_km: float = 8.0
    div_exit_km: float = 40.0
    div_min_gain_km: float = 15.0
    div_min_reversal_deg: float = 100.0
    div_other_field_km: float = 30.0  # 0 disables the other-field guard
    div_other_field_agl_ft: float = 5000.0
    # --- hourly and coverage
    censor_s: float = 300.0
    min_covered_frac: float = 0.95
    cov_low_agl_ft: float = 3000.0
    cov_low_km: float = 15.0
    cov_enroute_agl_ft: float = 20000.0

    def __post_init__(self) -> None:
        zero_ok = {"baro_offset_ft", "div_other_field_km"}
        for f in fields(self):
            if f.name not in zero_ok and getattr(self, f.name) <= 0:
                raise ValueError(f"{f.name} must be > 0, got {getattr(self, f.name)}")
        rules = [
            (self.r_near_km >= self.r_far_km, "r_near_km must be < r_far_km"),
            (self.near_agl_ft >= self.far_agl_ft, "near_agl_ft must be < far_agl_ft"),
            (self.low_near_km < self.r_far_km, "low_near_km must be >= r_far_km"),
            (self.low_near_agl_ft < self.far_agl_ft, "low_near_agl_ft must be >= far_agl_ft"),
            (self.hold_max_r_km > self.r_context_km, "hold_max_r_km must be <= r_context_km"),
            (self.div_exit_km > self.r_context_km, "div_exit_km must be <= r_context_km"),
            (self.gap_split_low_s < self.gap_split_s, "gap_split_low_s must be >= gap_split_s"),
            (self.min_step_s >= self.max_step_s, "min_step_s must be < max_step_s"),
            (self.min_covered_frac > 1, "min_covered_frac must be <= 1"),
        ]
        for bad, msg in rules:
            if bad:
                raise ValueError(msg)


DEFAULT_CONFIG: TrackConfig = TrackConfig()
