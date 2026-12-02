# src/hotel_icon_control/supervisor.py

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List
from datetime import datetime
from zoneinfo import ZoneInfo

from core.types import Sensors, Commands
from chwst_window_strategy import (
    active_chwst_window,
    forecast_p90_for_window,
    select_window_chwst,
)
from chwst_hysteresis import advance_confirmation, hold_remaining_s, night_lower_pressure
from chiller_staging_strategy import (
    CapacityTier,
    TierDecisionInput,
    TierDecisionState,
    TierPolicyConfig,
    active_staging_period,
    decide_capacity_tier,
    staging_temperature_pressure,
    next_mild_weather_mode,
)
from modules.chiller_sequencer import ChillerSequencer, ChillerState


# -------------------------
# Config / State
# -------------------------
@dataclass
class SupervisorConfig:
    # strict top-of-hour bucket
    hour_s: int = 3600

    # allow all chillers off?
    allow_zero_chiller: bool = False

    # optional interlocks for chiller start
    require_tower_before_chiller: bool = False
    require_cwp_before_chiller: bool = False
    stage_up_confirm_hours: int = 1
    stage_down_confirm_hours: int = 2
    stage_change_lock_s: int = 2 * 3600
    chws_sp_step_c: float = 0.5
    chws_sp_raise_large_step_c: float = 1.0
    chws_sp_raise_large_chwr_max_c: float = 12.0
    chws_sp_raise_chwr_max_c: float = 12.5
    chws_sp_lower_chwr_over_c: float = 13.0
    chws_sp_lower_chwr_min_c: float = 13.0
    chws_sp_immediate_lower_chwr_c: float = 13.5
    chws_sp_raise_confirm_hours: int = 1
    chws_sp_lower_confirm_hours: int = 2
    chws_sp_change_lock_s: int = 2 * 3600
    capacity_downshift_raise_lock_s: int = 3600
    chws_sp_min_c: float = 7.0
    chws_sp_max_c: float = 8.5
    chws_sp_raise_util_max: float = 0.80
    chws_sp_raise_future_chwr_limit_c: float = 13.5
    chws_sp_raise_high_util_bypass_chwr_max_c: float = 12.0
    chws_sp_raise_high_util_bypass_future_chwr_limit_c: float = 13.0
    chws_sp_chwr_rise_min_delta_c: float = 0.0
    chws_sp_lower_chwr_rising_confirm_hours: int = 2
    record_recommended_chws_sp_change: bool = True
    chwst_window_strategy_enabled: bool = False
    chwst_window_estimated_chwr_limit_c: float = 13.0
    chwst_window_actual_load_exceed_ratio: float = 1.10
    chwst_window_cool_mode_max_outdoor_c: float = 30.0
    chwst_window_cool_chwr_threshold_c: float = 13.5
    chwst_window_hot_chwr_threshold_c: float = 12.8
    chwst_daytime_hot_raise_estimated_chwr_max_c: float = 12.2
    chwst_night_raise_chwr_max_c: float = 12.0
    chwst_night_hot_raise_estimated_chwr_max_c: float = 12.8
    chwst_night_cool_raise_estimated_chwr_max_c: float = 13.2
    chwst_night_hot_chwr_threshold_c: float = 13.0
    chwst_min_dwell_s: int = 4 * 3600
    chwst_transition_confirmations: int = 2
    chwst_night_hot_lower_chwr_c: float = 13.0
    chwst_night_cool_lower_chwr_c: float = 13.5
    chwst_night_rapid_rise_c: float = 0.35
    capacity_tier_hysteresis_enabled: bool = True
    capacity_tier_large_small_ratio: float = 0.75
    mixed_to_large_load_kw: float = 2800.0
    mixed_to_large_min_chwr_c: float = 13.0
    mixed_to_large_chwr_c: float = 13.5
    mixed_to_large_lower_first_bypass_margin_kw: float = 300.0
    mixed_to_large_lower_first_bypass_horizon_s: int = 2 * 3600
    mixed_to_large_lower_first_future_chwr_c: float = 13.5
    mixed_to_large_morning_start_hour: int = 7
    mixed_to_large_morning_end_hour: int = 10
    large_to_mixed_load_kw: float = 2800.0
    large_to_mixed_chwr_c: float = 12.0
    large_to_mixed_confirm_hours: int = 2
    large_to_mixed_hard_capacity_guard_start_hour: int = 10
    large_to_mixed_hard_capacity_guard_end_hour: int = 22
    large_to_mixed_daytime_forecast_peak_kw: float = 2500.0
    large_to_mixed_daytime_current_load_kw: float = 2700.0
    large_to_mixed_daytime_chwr_c: float = 12.3
    recommended_combo_min_hold_s: int = 2 * 3600
    recommended_combo_break_chwr_c: float = 13.5
    three_period_staging_enabled: bool = False
    mild_weather_overlay_enabled: bool = False


@dataclass
class SupervisorState:
    chiller_state: ChillerState

    # strict top-of-hour bucket
    last_hour_bucket: int = -1

    # last discrete target
    last_chiller_target_n: int = 0
    stage_up_votes: int = 0
    stage_down_votes: int = 0
    last_stage_change_ts: int = -1
    last_stage_change_dir: int = 0
    chws_sp_c: float | None = None
    last_field_chws_sp_c: float | None = None
    last_recommended_chws_sp_c: float | None = None
    last_chws_sp_change_ts: int = -1
    last_chws_sp_change_source: str = ""
    chws_sp_raise_votes: int = 0
    chws_sp_lower_votes: int = 0
    chws_sp_chwr_rise_votes: int = 0
    last_capacity_downshift_ts: int = -1
    large_to_mixed_votes: int = 0
    last_recommended_combo_units: List[str] = field(default_factory=list)
    last_recommended_combo_change_ts: int = -1
    last_advisory_combo_units: List[str] = field(default_factory=list)
    last_advisory_combo_change_ts: int = -1
    confirmed_capacity_tier: str = ""
    capacity_tier_change_ts: int = -1
    capacity_tier_downshift_votes: int = 0
    staging_period_name: str = ""
    staging_risk_load_kw: float | None = None
    staging_forecast_2h_peak_kw: float | None = None
    staging_reason: str = ""
    mild_weather_mode_active: bool = False
    confirmed_target_units: List[str] = field(default_factory=list)
    last_chws_sp_action: str = "init"
    manual_field_chws_sp_config_mtime: float | None = None
    manual_field_chws_sp_value: float | None = None
    chwst_window_id: str = ""
    chwst_window_start_ts: int = -1
    chwst_window_end_ts: int = -1
    chwst_window_target_c: float | None = None
    chwst_window_forecast_sample_count: int = 0
    chwst_window_forecast_p90_kw: float | None = None
    chwst_window_units: List[str] = field(default_factory=list)
    chwst_window_effective_capacity_kw: float | None = None
    chwst_window_capacity_utilization: float | None = None
    chwst_window_current_chws_c: float | None = None
    chwst_window_current_chwr_c: float | None = None
    chwst_window_delta_t_c: float | None = None
    chwst_window_current_load_kw: float | None = None
    chwst_window_estimated_chwr_c: float | None = None
    chwst_window_reason: str = ""
    chwst_window_safety_ts: int = -1
    chwst_window_safety_reason: str = ""
    chwst_upstage_deferral_ts: int = -1
    chwst_upstage_deferral_window_id: str = ""
    chwst_upstage_deferral_reason: str = ""
    chwst_transition_ts: int = -1
    chwst_field_transition_ts: int = -1
    chwst_transition_from_c: float | None = None
    chwst_transition_to_c: float | None = None
    chwst_recommendation_change_ts: int = -1
    chwst_manual_field_reported_ts: int = -1
    chwst_lock_anchor_ts: int = -1
    chwst_lock_source: str = ""
    chwst_lock_remaining_s: int = 0
    chwst_lock_safety_override: bool = False
    chwst_raise_votes: int = 0
    chwst_lower_votes: int = 0
    chwst_pressure_reasons: List[str] = field(default_factory=list)
    chwst_pressure_threshold_c: float | None = None
    chwst_daily_cycle_id: str = ""
    chwst_daily_lower_done: bool = False
    chwst_daily_raise_done: bool = False
    chwst_daily_safety_lock_7: bool = False
    pending_chwst_target_c: float | None = None
    pending_chwst_reason: str = ""
    pending_chwst_executable_hold_c: float | None = None
    chwst_upstage_deferred_bucket: int = -1
    chwst_upstage_deferred_reason: str = ""
    chwst_upstage_deferred_target_c: float | None = None
    chwst_upstage_deferral_active: bool = False
    one_large_capacity_relief_active: bool = False
    one_large_capacity_relief_target_c: float | None = None

    # pending chiller starts (retry only at next top-of-hour)
    pending_chiller_start: List[str] = field(default_factory=list)
    pending_chiller_stop: List[str] = field(default_factory=list)

    # for measured-state transition tracking
    prev_chiller_on: Dict[str, int] = field(default_factory=dict)


def is_stage_change_reason(reason: str) -> bool:
    text = str(reason or "").strip()
    return text.startswith("stage_up(") or text.startswith("stage_down(")


# -------------------------
# Supervisor
# -------------------------
class Supervisor:
    def __init__(
        self,
        cfg: SupervisorConfig,
        chiller_seq: ChillerSequencer,
        tier_policy_cfg: TierPolicyConfig | None = None,
    ):
        self.cfg = cfg
        self.chiller_seq = chiller_seq
        self.tier_policy_cfg = tier_policy_cfg or TierPolicyConfig()

    def _count_on(self, on_dict: Dict[str, int]) -> int:
        return sum(1 for v in on_dict.values() if v == 1)

    def _is_single_unit_same_capacity_switch(
        self,
        n_on_now: int,
        n_target: int,
        start_units: List[str],
        stop_units: List[str],
    ) -> bool:
        """
        Block 1->1 same-capacity rotation.

        This is mainly to avoid cases like WCC1 -> WCC3 at night where the
        controller is only trying to rotate among identical large chillers.
        Large <-> small switching is still allowed because capacities differ.
        """
        if n_on_now != 1 or n_target != 1:
            return False
        if len(start_units) != 1 or len(stop_units) != 1:
            return False

        start_cap = float(self.chiller_seq.cfg.cap_kw.get(start_units[0], 0.0))
        stop_cap = float(self.chiller_seq.cfg.cap_kw.get(stop_units[0], 0.0))
        return abs(start_cap - stop_cap) < 1e-6

    def _is_same_capacity_combo_switch(
        self,
        s: Sensors,
        start_units: List[str],
        stop_units: List[str],
    ) -> bool:
        current_units = self._current_units(s)
        target_units = (current_units - set(stop_units)) | set(start_units)
        if current_units == target_units:
            return False

        def signature(units: set[str]) -> List[float]:
            return sorted(float(self.chiller_seq.cfg.cap_kw.get(c, 0.0)) for c in units)

        return signature(current_units) == signature(target_units)

    def _is_on_duty_same_capacity_rotation(
        self,
        s: Sensors,
        st: SupervisorState,
        start_units: List[str],
        stop_units: List[str],
    ) -> bool:
        if not self.chiller_seq.cfg.same_capacity_rotation_enabled:
            return False
        if not self._is_same_capacity_combo_switch(s, start_units, stop_units):
            return False

        current_units = self._current_units(s)
        target_units = (current_units - set(stop_units)) | set(start_units)
        current_runtime_s = sum(st.chiller_state.runtime_s.get(c, 0) for c in current_units)
        target_runtime_s = sum(st.chiller_state.runtime_s.get(c, 0) for c in target_units)
        runtime_gap_s = current_runtime_s - target_runtime_s
        return runtime_gap_s >= self.chiller_seq.cfg.same_capacity_rotation_min_gap_s

    def _forecast_peak_kw(self, s: Sensors) -> float:
        values = [float(s.load_kw or 0.0)]
        values.extend(
            float(value)
            for value in (s.load_pred_seq_kw or [])
            if value is not None
        )
        return max(values) if values else 0.0

    def _forecast_peak_kw_for_horizon(self, s: Sensors, horizon_s: int) -> float:
        values = [float(s.load_kw or 0.0)]
        long_seq = getattr(s, "load_pred_24h_seq_kw", None) or []
        long_dt_s = float(getattr(s, "load_pred_24h_dt_s", 0.0) or 0.0)
        if long_seq and long_dt_s > 0:
            steps = max(1, int(horizon_s / long_dt_s))
            values.extend(
                float(value)
                for value in long_seq[:steps]
                if value is not None
            )
        else:
            values.extend(
                float(value)
                for value in (s.load_pred_seq_kw or [])
                if value is not None
            )
        return max(values) if values else 0.0

    def _forecast_future_peak_kw_for_horizon(
        self,
        s: Sensors,
        horizon_s: int,
    ) -> float | None:
        long_seq = getattr(s, "load_pred_24h_seq_kw", None) or []
        long_dt_s = float(getattr(s, "load_pred_24h_dt_s", 0.0) or 0.0)
        if long_seq and long_dt_s > 0:
            steps = max(1, int(horizon_s / long_dt_s))
            values = [
                float(value)
                for value in long_seq[:steps]
                if value is not None
            ]
        else:
            values = [
                float(value)
                for value in (s.load_pred_seq_kw or [])
                if value is not None
            ]
        return max(values) if values else None

    def _estimate_chwr_after_chws_lower(
        self,
        s: Sensors,
        forecast_peak_kw: float,
    ) -> float | None:
        if s.chws_c is None or s.chwr_c is None or s.load_kw is None:
            return None
        current_load = float(s.load_kw or 0.0)
        if current_load <= 0:
            return None
        load_ratio = max(1.0, float(forecast_peak_kw) / current_load)
        current_delta_t = max(0.0, float(s.chwr_c) - float(s.chws_c))
        return float(s.chws_c) - self.cfg.chws_sp_step_c + current_delta_t * load_ratio

    def _should_bypass_lower_first_for_mixed_to_large(
        self,
        s: Sensors,
        st: SupervisorState,
    ) -> tuple[bool, float, float | None, float | None]:
        forecast_peak = self._forecast_peak_kw_for_horizon(
            s,
            self.cfg.mixed_to_large_lower_first_bypass_horizon_s,
        )
        chwr_delta_c = self._chwr_delta_from_previous_sample(s, st)
        projected_chwr = self._estimate_chwr_after_chws_lower(s, forecast_peak)
        load_climb_high = (
            forecast_peak
            >= self.cfg.mixed_to_large_load_kw
            + self.cfg.mixed_to_large_lower_first_bypass_margin_kw
        )
        chwr_rising = chwr_delta_c is not None and chwr_delta_c > 0.0
        future_chwr_high = (
            projected_chwr is not None
            and projected_chwr >= self.cfg.mixed_to_large_lower_first_future_chwr_c
        )
        return (
            (load_climb_high and chwr_rising) or future_chwr_high,
            forecast_peak,
            chwr_delta_c,
            projected_chwr,
        )

    def _capacity_tier(self, units: set[str]) -> str | None:
        if len(units) != 2:
            return None
        caps = sorted(
            float(self.chiller_seq.cfg.cap_kw.get(chiller, 0.0))
            for chiller in units
        )
        if caps[0] <= 0 or caps[1] <= 0:
            return None
        if caps[0] / max(caps[1], 1e-6) < self.cfg.capacity_tier_large_small_ratio:
            return "large_small"
        return "two_large"

    def _policy_capacity_tier(self, units: set[str]) -> CapacityTier | None:
        if len(units) == 1:
            unit = next(iter(units))
            capacity = float(self.chiller_seq.cfg.cap_kw.get(unit, 0.0))
            large_threshold = float(
                getattr(self.chiller_seq.cfg, "large_unit_capacity_threshold_kw", 2000.0)
            )
            if capacity >= large_threshold:
                return CapacityTier.ONE_LARGE
            return None
        tier = self._capacity_tier(units)
        if tier == "large_small":
            return CapacityTier.LARGE_SMALL
        if tier == "two_large":
            return CapacityTier.TWO_LARGE
        return None

    def _current_combo_available(self, s: Sensors, units: set[str]) -> bool:
        return all(
            int(s.chiller_available.get(unit, 1)) == 1
            and int(s.chiller_fault.get(unit, 0)) == 0
            for unit in units
        )

    def _reconcile_confirmed_capacity_tier(
        self,
        current_units: set[str],
        measured_tier: CapacityTier | None,
        confirmed_tier: CapacityTier,
        st: SupervisorState,
        notes: List[str],
    ) -> CapacityTier:
        if measured_tier is None or measured_tier == confirmed_tier:
            return confirmed_tier

        old_tier = confirmed_tier
        st.confirmed_capacity_tier = measured_tier.value
        st.confirmed_target_units = sorted(current_units)
        st.capacity_tier_downshift_votes = 0
        notes.append(
            "StagingPolicySync: "
            f"confirmed={old_tier.value}->{measured_tier.value} "
            f"units={'+'.join(sorted(current_units))} "
            "reason=field_actual_tier"
        )
        return measured_tier

    def _apply_three_period_staging_policy(
        self,
        s: Sensors,
        st: SupervisorState,
        notes: List[str],
    ) -> tuple[int, str, float | None, bool, str]:
        current_units = self._current_units(s)
        measured_tier = self._policy_capacity_tier(current_units)
        try:
            confirmed_tier = CapacityTier(st.confirmed_capacity_tier)
        except (TypeError, ValueError):
            confirmed_tier = measured_tier

        if confirmed_tier is None:
            confirmed_tier = CapacityTier.ONE_LARGE

        if not st.confirmed_capacity_tier:
            st.confirmed_capacity_tier = confirmed_tier.value
            if not st.confirmed_target_units and measured_tier is not None:
                st.confirmed_target_units = sorted(current_units)

        confirmed_tier = self._reconcile_confirmed_capacity_tier(
            current_units=current_units,
            measured_tier=measured_tier,
            confirmed_tier=confirmed_tier,
            st=st,
            notes=notes,
        )

        forecast_peak = self._forecast_future_peak_kw_for_horizon(s, 2 * 3600)
        st.staging_forecast_2h_peak_kw = forecast_peak
        previous_chwr_ts = st.chiller_state.last_ts
        chwr_age_s = (
            int(s.ts) - int(previous_chwr_ts)
            if previous_chwr_ts is not None
            else -1
        )
        policy_current_tier = measured_tier or confirmed_tier
        prior_chwr_quality_ok = (
            policy_current_tier != CapacityTier.ONE_LARGE
            or str(st.chiller_state.last_chwr_quality) == "good"
        )
        chwr_delta = None
        if (
            str(getattr(s, "chwr_quality", "unavailable")) == "good"
            and s.chwr_c is not None
            and 0 < chwr_age_s <= 2 * int(self.cfg.hour_s)
            and prior_chwr_quality_ok
        ):
            chwr_delta = self._chwr_delta_from_previous_sample(s, st)
        policy_cfg = self.tier_policy_cfg
        decision_input = TierDecisionInput(
            ts=int(s.ts),
            current_tier=policy_current_tier,
            current_load_kw=float(s.load_kw) if s.load_kw is not None else None,
            forecast_2h_peak_kw=forecast_peak,
            chwr_c=float(s.chwr_c) if s.chwr_c is not None else None,
            chwr_delta_c=chwr_delta,
            chwr_quality=str(getattr(s, "chwr_quality", "unavailable")),
            current_combo_available=self._current_combo_available(s, current_units),
            outdoor_temp_c=s.outdoor_temp_c,
            outdoor_temp_2h_peak_c=s.outdoor_temp_2h_peak_c,
            mild_weather_mode_active=st.mild_weather_mode_active,
            field_chws_sp_c=getattr(s, "field_chws_sp_c", None),
            field_chws_sp_source=str(getattr(s, "field_chws_sp_source", "") or ""),
            terminal_day_downshift_blocked=bool(
                getattr(s, "terminal_day_downshift_blocked", False)
            ),
            terminal_night_downshift_blocked=bool(
                getattr(s, "terminal_night_downshift_blocked", False)
            ),
        )
        decision = decide_capacity_tier(
            decision_input,
            TierDecisionState(
                confirmed_tier=confirmed_tier,
                last_tier_change_ts=int(st.capacity_tier_change_ts),
                downshift_votes=int(st.capacity_tier_downshift_votes),
                period_name=str(st.staging_period_name or ""),
            ),
            policy_cfg,
        )
        weather_mode, chwr_threshold, rapid_rise, temperature_pressure = (
            staging_temperature_pressure(decision_input, policy_cfg)
        )

        st.capacity_tier_downshift_votes = int(decision.downshift_votes)
        st.staging_period_name = decision.period_name
        st.staging_risk_load_kw = decision.risk_load_kw
        st.staging_reason = decision.reason

        actual_text = "NA" if s.load_kw is None else f"{float(s.load_kw):.1f}"
        peak_text = "NA" if forecast_peak is None else f"{forecast_peak:.1f}"
        risk_text = "NA" if decision.risk_load_kw is None else f"{decision.risk_load_kw:.1f}"
        chwr_text = "NA" if s.chwr_c is None else f"{float(s.chwr_c):.2f}"
        delta_text = "NA" if chwr_delta is None else f"{chwr_delta:.2f}"
        outdoor_text = (
            "NA" if s.outdoor_temp_c is None else f"{float(s.outdoor_temp_c):.1f}"
        )
        outdoor_peak_text = (
            "NA"
            if s.outdoor_temp_2h_peak_c is None
            else f"{float(s.outdoor_temp_2h_peak_c):.1f}"
        )
        notes.append(
            "StagingPolicy: "
            f"period={decision.period_name} "
            f"current={confirmed_tier.value} target={decision.target_tier.value} "
            f"actual={actual_text}kW peak2h={peak_text}kW risk={risk_text}kW "
            f"chwr={chwr_text}C delta={delta_text}C "
            f"outdoor={outdoor_text}C outdoor_peak2h={outdoor_peak_text}C "
            f"weather_mode={weather_mode} chwr_threshold={chwr_threshold:.1f}C "
            f"rapid_rise={str(rapid_rise).lower()} "
            f"temperature_pressure={str(temperature_pressure).lower()} "
            f"votes={decision.downshift_votes} reason={decision.reason}"
        )
        n_target = 1 if decision.target_tier == CapacityTier.ONE_LARGE else 2
        capacity_reference_kw = forecast_peak
        if (
            decision.reason == "downshift_two_large_night_immediate"
            and s.load_kw is not None
        ):
            capacity_reference_kw = float(s.load_kw)
        return (
            n_target,
            decision.target_tier.value,
            capacity_reference_kw,
            bool(decision.changed),
            confirmed_tier.value,
        )

    def _local_hour(self, ts: int) -> int:
        timezone = getattr(self.chiller_seq.cfg, "weekly_lead_timezone", "Asia/Hong_Kong")
        return datetime.fromtimestamp(int(ts), tz=ZoneInfo(timezone)).hour

    @staticmethod
    def _hour_in_window(hour: int, start_hour: int, end_hour: int) -> bool:
        start_hour %= 24
        end_hour %= 24
        if start_hour == end_hour:
            return True
        if start_hour < end_hour:
            return start_hour <= hour < end_hour
        return hour >= start_hour or hour < end_hour

    def _morning_mixed_to_large_allowed(
        self,
        s: Sensors,
        st: SupervisorState,
        notes: List[str],
    ) -> bool:
        chwr = float(s.chwr_c) if s.chwr_c is not None else None
        if chwr is None or chwr >= self.cfg.chws_sp_lower_chwr_over_c:
            return False
        if not self._hour_in_window(
            self._local_hour(s.ts),
            self.cfg.mixed_to_large_morning_start_hour,
            self.cfg.mixed_to_large_morning_end_hour,
        ):
            return False

        forecast_peak = self._forecast_peak_kw_for_horizon(
            s,
            getattr(self.chiller_seq.cfg, "long_forecast_horizon_s", 2 * 3600),
        )
        current_load = float(s.load_kw or 0.0)
        rising_load = forecast_peak > current_load
        morning_threshold = max(
            self.cfg.mixed_to_large_load_kw,
            float(
                getattr(
                    self.chiller_seq.cfg,
                    "large_small_soft_capacity_kw",
                    self.cfg.mixed_to_large_load_kw + 200.0,
                )
            ),
        )
        chwr_delta = self._chwr_delta_from_previous_sample(s, st)
        chwr_rising = chwr_delta is not None and chwr_delta > 0.0
        if chwr_rising:
            morning_threshold = min(morning_threshold, self.cfg.mixed_to_large_load_kw)

        if forecast_peak < morning_threshold or not rising_load:
            return False

        notes.append(
            "Gate: allow_large_small_to_two_large "
            "morning_peak_forecast "
            f"(current={current_load:.1f}kW,"
            f" peak2h={forecast_peak:.1f}kW,"
            f" threshold={morning_threshold:.1f}kW,"
            f" chwr_delta={chwr_delta if chwr_delta is not None else 'NA'})"
        )
        return True

    def _capacity_tier_switch_blocked(
        self,
        s: Sensors,
        st: SupervisorState,
        start_units: List[str],
        stop_units: List[str],
        notes: List[str],
    ) -> bool:
        if not self.cfg.capacity_tier_hysteresis_enabled:
            st.large_to_mixed_votes = 0
            return False
        if not start_units or not stop_units:
            return False

        current_units = self._current_units(s)
        target_units = (current_units - set(stop_units)) | set(start_units)
        if len(current_units) != len(target_units):
            return False

        current_tier = self._capacity_tier(current_units)
        target_tier = self._capacity_tier(target_units)
        if current_tier is None or target_tier is None or current_tier == target_tier:
            st.large_to_mixed_votes = 0
            return False

        forecast_peak = self._forecast_peak_kw(s)
        chwr = float(s.chwr_c) if s.chwr_c is not None else None

        if current_tier == "large_small" and target_tier == "two_large":
            st.large_to_mixed_votes = 0
            current_soft_capacity = self._soft_effective_capacity_for_units(s, current_units)
            capacity_risk_peak = self._forecast_peak_kw_for_horizon(
                s,
                getattr(self.chiller_seq.cfg, "long_forecast_horizon_s", 2 * 3600),
            )
            if capacity_risk_peak > current_soft_capacity:
                notes.append(
                    "Gate: allow_large_small_to_two_large "
                    "soft_capacity_exceeded "
                    f"(peak2h={capacity_risk_peak:.1f}kW,"
                    f" soft_capacity={current_soft_capacity:.1f}kW)"
                )
                return False
            if self._morning_mixed_to_large_allowed(s, st, notes):
                return False
            chws_sp_c = getattr(s, "chws_sp_c", None)
            if (
                chwr is not None
                and chwr > self.cfg.chws_sp_lower_chwr_over_c
                and chws_sp_c is not None
                and float(chws_sp_c) > self.cfg.chws_sp_min_c
            ):
                (
                    bypass_lower_first,
                    risk_peak_kw,
                    chwr_delta_c,
                    projected_chwr,
                ) = self._should_bypass_lower_first_for_mixed_to_large(s, st)
                if bypass_lower_first:
                    notes.append(
                        "Gate: allow_large_small_to_two_large "
                        "despite lower_chws_sp_first "
                        f"(peak2h={risk_peak_kw:.1f}kW,"
                        f" chwr_delta={chwr_delta_c if chwr_delta_c is not None else 'NA'},"
                        f" projected_chwr_after_lower={projected_chwr if projected_chwr is not None else 'NA'})"
                    )
                    return False
                notes.append(
                    "Gate: blocked capacity_tier_hysteresis large_small->two_large "
                    f"reason=lower_chws_sp_first(chwr={chwr:.2f}C,"
                    f" sp={float(chws_sp_c):.1f}C)"
                )
                return True
            if (
                (
                    forecast_peak >= self.cfg.mixed_to_large_load_kw
                    and chwr is not None
                    and chwr >= self.cfg.mixed_to_large_min_chwr_c
                )
                or (chwr is not None and chwr >= self.cfg.mixed_to_large_chwr_c)
            ):
                return False
            notes.append(
                "Gate: blocked capacity_tier_hysteresis large_small->two_large "
                f"(forecast_peak={forecast_peak:.1f}kW, threshold={self.cfg.mixed_to_large_load_kw:.1f}kW"
                f", chwr={chwr if chwr is not None else 'NA'}"
                f" < {self.cfg.mixed_to_large_min_chwr_c:.1f}C)"
            )
            return True

        if current_tier == "two_large" and target_tier == "large_small":
            if self._large_to_mixed_soft_downshift_allowed(
                s=s,
                st=st,
                target_units=target_units,
                notes=notes,
            ):
                st.large_to_mixed_votes = 0
                return False
            chwr_delta_c = self._chwr_delta_from_previous_sample(s, st)
            if (
                forecast_peak <= self.cfg.large_to_mixed_load_kw
                and chwr is not None
                and chwr < self.cfg.large_to_mixed_chwr_c
                and chwr_delta_c is not None
                and chwr_delta_c <= 0.0
            ):
                st.large_to_mixed_votes += 1
                if st.large_to_mixed_votes >= self.cfg.large_to_mixed_confirm_hours:
                    st.large_to_mixed_votes = 0
                    return False
                notes.append(
                    "Gate: blocked capacity_tier_hysteresis two_large->large_small "
                    f"confirm {st.large_to_mixed_votes}/{self.cfg.large_to_mixed_confirm_hours}"
                    f" (forecast_peak={forecast_peak:.1f}kW, chwr={chwr:.2f}C,"
                    f" delta={chwr_delta_c:.2f}C)"
                )
                return True
            st.large_to_mixed_votes = 0
            notes.append(
                "Gate: blocked capacity_tier_hysteresis two_large->large_small "
                f"(forecast_peak={forecast_peak:.1f}kW, threshold={self.cfg.large_to_mixed_load_kw:.1f}kW"
                f", chwr={chwr if chwr is not None else 'NA'}"
                f" >= {self.cfg.large_to_mixed_chwr_c:.1f}C"
                f" or delta={chwr_delta_c if chwr_delta_c is not None else 'NA'} > 0C)"
            )
            return True

        return False

    def _cooling_ready(self, s: Sensors) -> bool:
        if self.cfg.require_tower_before_chiller and self._count_on(s.tower_on) <= 0:
            return False
        if self.cfg.require_cwp_before_chiller and s.pump_on.get("CWP", 1) == 0:
            return False
        return True

    def _effective_capacity_after_stop(self, s: Sensors, stop_units: List[str]) -> float:
        stop_set = set(stop_units)
        remaining_units = self._current_units(s) - stop_set
        return self._effective_capacity_for_units(remaining_units)

    def _current_units(self, s: Sensors) -> set[str]:
        return {
            chiller for chiller, is_on in s.chiller_on.items()
            if int(is_on) == 1
            and int(s.chiller_available.get(chiller, 1)) == 1
            and int(s.chiller_fault.get(chiller, 0)) == 0
        }

    def _normalize_chiller_runtime_state(
        self,
        s: Sensors,
        st: SupervisorState,
        notes: List[str],
    ) -> None:
        configured_units = set(getattr(self.chiller_seq.cfg, "chillers", []) or [])
        if not configured_units:
            configured_units = set(s.chiller_on)
        disabled_units = set(
            getattr(self.chiller_seq.cfg, "permanently_disabled_chillers", []) or []
        )
        eligible_units = {
            unit
            for unit in configured_units
            if unit not in disabled_units
            and int(s.chiller_available.get(unit, 0)) == 1
            and int(s.chiller_fault.get(unit, 1)) == 0
        }
        raw_running_units = {
            unit for unit, is_on in s.chiller_on.items()
            if unit not in disabled_units and int(is_on) == 1
        }
        effective_units = self._current_units(s)

        def unique_sorted(values: List[str]) -> List[str]:
            return sorted({unit for unit in values if unit in eligible_units})

        before = {
            "confirmed": list(st.confirmed_target_units),
            "advisory": list(st.last_advisory_combo_units),
            "start": list(st.pending_chiller_start),
            "stop": list(st.pending_chiller_stop),
        }

        confirmed = unique_sorted(st.confirmed_target_units)
        if self._policy_capacity_tier(set(confirmed)) is None:
            measured_tier = self._policy_capacity_tier(effective_units)
            if measured_tier is not None:
                confirmed = sorted(effective_units)
                st.confirmed_capacity_tier = measured_tier.value
        st.confirmed_target_units = confirmed

        advisory = unique_sorted(st.last_advisory_combo_units)
        if self._policy_capacity_tier(set(advisory)) is None:
            if self._policy_capacity_tier(effective_units) is not None:
                advisory = sorted(effective_units)
        st.last_advisory_combo_units = advisory

        st.pending_chiller_start = sorted({
            unit
            for unit in st.pending_chiller_start
            if unit in eligible_units and unit not in raw_running_units
        })
        st.pending_chiller_stop = sorted({
            unit
            for unit in st.pending_chiller_stop
            if unit in configured_units and unit in raw_running_units
        })

        after = {
            "confirmed": list(st.confirmed_target_units),
            "advisory": list(st.last_advisory_combo_units),
            "start": list(st.pending_chiller_start),
            "stop": list(st.pending_chiller_stop),
        }
        if after != before:
            notes.append(f"StateRepair: chiller_runtime_state {before} -> {after}")

    def _normalize_pending_for_required_tier(
        self,
        s: Sensors,
        st: SupervisorState,
        required_capacity_tier: str | None,
        notes: List[str],
    ) -> None:
        if not required_capacity_tier:
            return
        effective_units = self._current_units(s)
        current_tier = self._policy_capacity_tier(effective_units)
        projected_units = (
            effective_units - set(st.pending_chiller_stop)
        ) | set(st.pending_chiller_start)
        projected_tier = self._policy_capacity_tier(projected_units)
        if (
            current_tier is not None
            and current_tier.value == required_capacity_tier
            and st.pending_chiller_start + st.pending_chiller_stop
            and (projected_tier is None or projected_tier.value != required_capacity_tier)
        ):
            before_start = list(st.pending_chiller_start)
            before_stop = list(st.pending_chiller_stop)
            st.pending_chiller_start = []
            st.pending_chiller_stop = []
            notes.append(
                "StateRepair: pending_tier_conflict "
                f"required={required_capacity_tier} "
                f"start={before_start}->[] stop={before_stop}->[]"
            )

    def _target_units_from_proposal(
        self,
        s: Sensors,
        start_units: List[str],
        stop_units: List[str],
    ) -> set[str]:
        return (self._current_units(s) - set(stop_units)) | set(start_units)

    def _effective_capacity_for_units(self, units: set[str]) -> float:
        effective_capacity_fn = getattr(self.chiller_seq, "effective_capacity_kw", None)
        if effective_capacity_fn is not None:
            return float(effective_capacity_fn(units))
        capacity = sum(float(self.chiller_seq.cfg.cap_kw.get(chiller, 0.0)) for chiller in units)
        return capacity - float(getattr(self.chiller_seq.cfg, "reserve_kw", 0.0))

    def _soft_effective_capacity_for_units(self, s: Sensors, units: set[str]) -> float:
        soft_capacity_fn = getattr(self.chiller_seq, "_soft_effective_capacity_kw", None)
        if soft_capacity_fn is not None:
            return float(soft_capacity_fn(s, sorted(units)))
        return self._effective_capacity_for_units(units)

    def _large_to_mixed_soft_downshift_allowed(
        self,
        s: Sensors,
        st: SupervisorState,
        target_units: set[str],
        notes: List[str],
    ) -> bool:
        chwr = float(s.chwr_c) if s.chwr_c is not None else None
        if chwr is None:
            return False
        soft_chwr_max = float(
            getattr(
                self.chiller_seq.cfg,
                "large_small_soft_chwr_max_c",
                self.cfg.mixed_to_large_min_chwr_c,
            )
        )
        if chwr >= soft_chwr_max:
            return False

        forecast_peak = self._forecast_peak_kw_for_horizon(
            s,
            getattr(self.chiller_seq.cfg, "long_forecast_horizon_s", 2 * 3600),
        )
        forecast_future_peak = self._forecast_future_peak_kw_for_horizon(
            s,
            getattr(self.chiller_seq.cfg, "long_forecast_horizon_s", 2 * 3600),
        )
        chwr_delta_c = self._chwr_delta_from_previous_sample(s, st)
        if active_staging_period(int(s.ts)).name == "night":
            policy_cfg = self.tier_policy_cfg
            policy_input = TierDecisionInput(
                ts=int(s.ts),
                current_tier=CapacityTier.TWO_LARGE,
                current_load_kw=float(s.load_kw) if s.load_kw is not None else None,
                forecast_2h_peak_kw=forecast_future_peak,
                chwr_c=chwr,
                chwr_delta_c=chwr_delta_c,
                outdoor_temp_c=s.outdoor_temp_c,
                outdoor_temp_2h_peak_c=s.outdoor_temp_2h_peak_c,
            )
            weather_mode, _, _, _ = staging_temperature_pressure(
                policy_input,
                policy_cfg,
            )
            if weather_mode == "cool":
                allowed = (
                    s.load_kw is not None
                    and float(s.load_kw)
                    < policy_cfg.night_two_to_mixed_cool_current_kw
                    and chwr < policy_cfg.night_two_to_mixed_cool_chwr_c
                    and chwr_delta_c is not None
                    and chwr_delta_c
                    <= policy_cfg.night_two_to_mixed_chwr_rise_max_c
                )
            else:
                allowed = (
                    s.load_kw is not None
                    and float(s.load_kw) <= policy_cfg.night_two_to_mixed_current_kw
                    and chwr < policy_cfg.night_two_to_mixed_hot_chwr_c
                    and chwr_delta_c is not None
                    and chwr_delta_c
                    <= policy_cfg.night_two_to_mixed_chwr_rise_max_c
                )
            notes.append(
                "Gate: "
                f"{'allow' if allowed else 'blocked'} capacity_tier_hysteresis "
                "two_large->large_small reason=night_"
                f"{weather_mode}_policy(current={float(s.load_kw) if s.load_kw is not None else 'NA'}kW,"
                f" peak2h_future={forecast_future_peak if forecast_future_peak is not None else 'NA'}kW,"
                f" chwr={chwr:.2f}C,"
                f" chwr_delta={chwr_delta_c if chwr_delta_c is not None else 'NA'}C)"
            )
            return allowed

        soft_capacity = self._soft_effective_capacity_for_units(s, target_units)
        if self._hour_in_window(
            self._local_hour(s.ts),
            self.cfg.large_to_mixed_hard_capacity_guard_start_hour,
            self.cfg.large_to_mixed_hard_capacity_guard_end_hour,
        ):
            hard_capacity = self._effective_capacity_for_units(target_units)
            hard_limit = min(float(self.cfg.large_to_mixed_load_kw), hard_capacity)
            current_load = float(s.load_kw or 0.0)
            if max(current_load, forecast_peak) > hard_limit:
                notes.append(
                    "Gate: blocked capacity_tier_hysteresis two_large->large_small "
                    "reason=daytime_hard_capacity_guard"
                    f"(current={current_load:.1f}kW,"
                    f" peak2h={forecast_peak:.1f}kW,"
                    f" hard_limit={hard_limit:.1f}kW,"
                    f" soft_capacity={soft_capacity:.1f}kW)"
                )
                return False
            if (
                forecast_future_peak is None
                or forecast_future_peak > self.cfg.large_to_mixed_daytime_forecast_peak_kw
                or current_load > self.cfg.large_to_mixed_daytime_current_load_kw
                or chwr >= self.cfg.large_to_mixed_daytime_chwr_c
                or chwr_delta_c is None
                or chwr_delta_c > 0.0
            ):
                notes.append(
                    "Gate: blocked capacity_tier_hysteresis two_large->large_small "
                    "reason=daytime_soft_downshift_guard"
                    f"(current={current_load:.1f}kW,"
                    f" current_limit={self.cfg.large_to_mixed_daytime_current_load_kw:.1f}kW,"
                    f" peak2h_future={forecast_future_peak if forecast_future_peak is not None else 'NA'}kW,"
                    f" peak2h_limit={self.cfg.large_to_mixed_daytime_forecast_peak_kw:.1f}kW,"
                    f" chwr={chwr:.2f}C,"
                    f" chwr_limit={self.cfg.large_to_mixed_daytime_chwr_c:.1f}C,"
                    f" chwr_delta={chwr_delta_c if chwr_delta_c is not None else 'NA'}C)"
                )
                return False

        if forecast_peak > soft_capacity:
            return False

        if chwr_delta_c is None:
            return False

        slope_c_per_h = chwr_delta_c / max(
            (int(s.ts) - int(st.chiller_state.last_ts or s.ts)) / 3600.0,
            1e-6,
        )
        horizon_h = float(
            getattr(self.chiller_seq.cfg, "long_forecast_horizon_s", 2 * 3600)
        ) / 3600.0
        projected_chwr = chwr + max(0.0, slope_c_per_h) * horizon_h
        max_chwr = float(
            getattr(self.chiller_seq.cfg, "night_stage_down_max_chwr_c", 14.0)
        )
        if projected_chwr > max_chwr:
            return False

        notes.append(
            "Gate: allow capacity_tier_hysteresis two_large->large_small "
            f"soft_downshift(forecast_peak={forecast_peak:.1f}kW,"
            f" soft_capacity={soft_capacity:.1f}kW,"
            f" chwr={chwr:.2f}C, projected_chwr={projected_chwr:.2f}C)"
        )
        return True

    def _locked_combo_available(self, s: Sensors, locked_units: set[str]) -> bool:
        for chiller in locked_units:
            if int(s.chiller_available.get(chiller, 1)) != 1:
                return False
            if int(s.chiller_fault.get(chiller, 0)) == 1:
                return False
        return True

    def _combo_hold_break_reason(
        self,
        s: Sensors,
        n_target: int,
        locked_units: set[str],
    ) -> str | None:
        if len(locked_units) != n_target:
            return "target_count_changed"
        if not self._locked_combo_available(s, locked_units):
            return "locked_combo_unavailable"
        if s.chwr_c is not None and float(s.chwr_c) >= self.cfg.recommended_combo_break_chwr_c:
            return f"high_chwr({float(s.chwr_c):.2f}C)"
        forecast_peak = self._forecast_peak_kw(s)
        effective_capacity = self._effective_capacity_for_units(locked_units)
        if forecast_peak > effective_capacity:
            return (
                f"locked_combo_capacity_insufficient("
                f"forecast_peak={forecast_peak:.1f}kW,"
                f" effective_capacity={effective_capacity:.1f}kW)"
            )
        return None

    def _apply_recommended_combo_hold(
        self,
        s: Sensors,
        st: SupervisorState,
        n_target: int,
        proposal,
        notes: List[str],
    ):
        hold_s = int(self.cfg.recommended_combo_min_hold_s)
        if hold_s <= 0 or not st.last_recommended_combo_units:
            return proposal
        if st.last_recommended_combo_change_ts < 0:
            return proposal

        age_s = int(s.ts) - int(st.last_recommended_combo_change_ts)
        if age_s < 0 or age_s >= hold_s:
            return proposal

        locked_units = set(st.last_recommended_combo_units)
        break_reason = self._combo_hold_break_reason(s, n_target, locked_units)
        if break_reason is not None:
            notes.append(
                "Gate: break recommended_combo_hold "
                f"reason={break_reason}, age={age_s / 3600.0:.1f}h"
            )
            return proposal

        proposed_units = self._target_units_from_proposal(
            s=s,
            start_units=list(getattr(proposal, "start", []) or []),
            stop_units=list(getattr(proposal, "stop", []) or []),
        )
        if proposed_units == locked_units:
            return proposal

        current_units = self._current_units(s)
        forced_start = sorted(locked_units - current_units)
        forced_stop = sorted(current_units - locked_units)
        notes.append(
            "Gate: recommended_combo_hold "
            f"keep={sorted(locked_units)}, age={age_s / 3600.0:.1f}h"
        )
        return type(proposal)(start=forced_start, stop=forced_stop)

    def _update_recommended_combo_hold_state(
        self,
        s: Sensors,
        st: SupervisorState,
        recommended_units: set[str],
    ) -> None:
        normalized = sorted(recommended_units)
        if normalized != sorted(st.last_recommended_combo_units):
            st.last_recommended_combo_units = normalized
            st.last_recommended_combo_change_ts = int(s.ts)

    def _apply_stage_anti_hunting(
        self,
        s: Sensors,
        st: SupervisorState,
        desired_n_target: int,
        n_on_now: int,
        notes: List[str],
    ) -> tuple[int, bool]:
        if desired_n_target == n_on_now:
            st.stage_up_votes = 0
            st.stage_down_votes = 0
            return desired_n_target, False

        direction = 1 if desired_n_target > n_on_now else -1
        if direction > 0:
            st.stage_up_votes += 1
            st.stage_down_votes = 0
        else:
            st.stage_down_votes += 1
            st.stage_up_votes = 0

        if (
            st.last_stage_change_ts >= 0
            and st.last_stage_change_dir != 0
            and direction == -st.last_stage_change_dir
            and (s.ts - st.last_stage_change_ts) < self.cfg.stage_change_lock_s
        ):
            hold_hours = (self.cfg.stage_change_lock_s - (s.ts - st.last_stage_change_ts)) / 3600.0
            notes.append(
                f"Gate: blocked stage {'up' if direction > 0 else 'down'} by {self.cfg.stage_change_lock_s // 3600}h lock "
                f"(remaining {hold_hours:.1f}h)"
            )
            return n_on_now, True

        required_votes = (
            self.cfg.stage_up_confirm_hours
            if direction > 0
            else self.cfg.stage_down_confirm_hours
        )
        current_votes = st.stage_up_votes if direction > 0 else st.stage_down_votes
        if current_votes < required_votes:
            notes.append(
                f"Gate: stage {'up' if direction > 0 else 'down'} waiting for confirmation "
                f"({current_votes}/{required_votes})"
            )
            return n_on_now, True

        return desired_n_target, False

    def _update_measured_switch_times(self, s: Sensors, st: SupervisorState) -> None:
        """
        Update last_on_ts / last_off_ts from measured ON state transitions,
        not from issued commands.
        """
        now = s.ts
        prev_states = dict(st.prev_chiller_on)
        had_prev_states = len(prev_states) > 0
        disabled_units = set(
            getattr(self.chiller_seq.cfg, "permanently_disabled_chillers", []) or []
        )
        prev_on_count = sum(
            1 for unit, value in prev_states.items()
            if unit not in disabled_units and int(value) == 1
        )
        curr_on_count = sum(
            1 for unit, value in s.chiller_on.items()
            if unit not in disabled_units and int(value) == 1
        )
        prev_units = {
            unit for unit, value in prev_states.items()
            if unit not in disabled_units and int(value) == 1
        }
        curr_units = {
            unit for unit, value in s.chiller_on.items()
            if unit not in disabled_units and int(value) == 1
        }
        prev_tier = self._policy_capacity_tier(prev_units)
        curr_tier = self._policy_capacity_tier(curr_units)
        if had_prev_states and curr_tier is not None:
            previous_stable_tier = prev_tier
            if previous_stable_tier is None:
                try:
                    previous_stable_tier = CapacityTier(st.confirmed_capacity_tier)
                except (TypeError, ValueError):
                    previous_stable_tier = None
            if previous_stable_tier is not None and curr_tier != previous_stable_tier:
                st.capacity_tier_change_ts = int(now)

        for c in self.chiller_seq.cfg.chillers:
            prev = st.prev_chiller_on.get(c)
            curr = 1 if c not in disabled_units and s.chiller_on.get(c, 0) == 1 else 0

            if prev is None:
                st.prev_chiller_on[c] = curr
                continue

            if prev == 0 and curr == 1:
                st.chiller_state.last_on_ts[c] = now
            elif prev == 1 and curr == 0:
                st.chiller_state.last_off_ts[c] = now

            st.prev_chiller_on[c] = curr

        if had_prev_states and curr_on_count != prev_on_count:
            st.last_stage_change_ts = int(now)
            st.last_stage_change_dir = 1 if curr_on_count > prev_on_count else -1
            st.stage_up_votes = 0
            st.stage_down_votes = 0

    def _accumulate_runtime(self, s: Sensors, st: SupervisorState, dt_s: int):
        disabled_units = set(
            getattr(self.chiller_seq.cfg, "permanently_disabled_chillers", []) or []
        )
        for c, v in s.chiller_on.items():
            if c not in disabled_units and v == 1:
                st.chiller_state.runtime_s[c] = st.chiller_state.runtime_s.get(c, 0) + dt_s

    def _initial_chws_sp(self, s: Sensors) -> float | None:
        if s.chws_c is None:
            return None
        step = max(self.cfg.chws_sp_step_c, 1e-6)
        rounded = round(float(s.chws_c) / step) * step
        return min(max(rounded, self.cfg.chws_sp_min_c), self.cfg.chws_sp_max_c)

    def _normalize_chwst_target(self, value: float) -> float:
        lower = float(self.cfg.chws_sp_min_c)
        upper = float(self.cfg.chws_sp_max_c)
        clipped = min(max(float(value), lower), upper)
        levels = [lower + 0.5 * index for index in range(int(round((upper - lower) / 0.5)) + 1)]
        return min(levels, key=lambda level: (abs(level - clipped), -level))

    def _step_chwst_target(self, current: float, desired: float) -> float:
        lower = float(self.cfg.chws_sp_min_c)
        upper = float(self.cfg.chws_sp_max_c)
        current_level = self._normalize_chwst_target(current)
        desired_level = self._normalize_chwst_target(desired)
        if desired_level > current_level:
            return desired_level
        if desired_level < current_level:
            return max(current_level - 0.5, lower)
        return current_level

    def _sync_chws_sp_to_sensors(self, s: Sensors, st: SupervisorState) -> None:
        self._prepare_chwst_daily_limits(s, st)
        manual_reported_ts = getattr(s, "manual_field_chws_sp_reported_ts", None)
        if (
            manual_reported_ts is not None
            and 0 <= int(manual_reported_ts) <= int(s.ts)
        ):
            st.chwst_manual_field_reported_ts = max(
                int(st.chwst_manual_field_reported_ts or -1),
                int(manual_reported_ts),
            )
        field_sp = getattr(s, "field_chws_sp_c", None)
        field_sp_source = str(getattr(s, "field_chws_sp_source", "") or "")
        lock_sync_sources = {
            "configured_point",
            "manual_current_config",
        }
        if field_sp is not None:
            field_sp = min(
                max(float(field_sp), self.cfg.chws_sp_min_c),
                self.cfg.chws_sp_max_c,
            )
            if (
                st.last_field_chws_sp_c is not None
                and abs(float(st.last_field_chws_sp_c) - field_sp) >= 0.5
            ):
                field_change_reason = (
                    "field_safety_change"
                    if field_sp < float(st.last_field_chws_sp_c)
                    and str(st.last_chws_sp_action)
                    in {"safety_lowered", "forecast_safety_lowered"}
                    else "field_change"
                )
                self._record_chwst_daily_transition(
                    st,
                    from_c=float(st.last_field_chws_sp_c),
                    to_c=field_sp,
                    reason=field_change_reason,
                )
                st.chwst_transition_ts = int(s.ts)
                st.chwst_field_transition_ts = int(s.ts)
                st.chwst_transition_from_c = float(st.last_field_chws_sp_c)
                st.chwst_transition_to_c = field_sp
                st.chwst_raise_votes = 0
                st.chwst_lower_votes = 0
            if st.chws_sp_c is None:
                st.chws_sp_raise_votes = 0
                st.chws_sp_lower_votes = 0
                st.last_chws_sp_action = "initialized_from_field_chws_sp"
            elif abs(float(st.chws_sp_c) - field_sp) >= 0.05:
                st.chws_sp_raise_votes = 0
                st.chws_sp_lower_votes = 0
                if field_sp_source in lock_sync_sources:
                    st.last_chws_sp_change_ts = int(s.ts)
                    st.last_chws_sp_change_source = "field"
                    st.last_chws_sp_action = "synced_from_field_chws_sp"
                else:
                    st.last_chws_sp_action = "corrected_field_chws_sp_without_lock"
            st.chws_sp_c = field_sp
            st.last_field_chws_sp_c = field_sp
            if st.last_recommended_chws_sp_c is None:
                st.last_recommended_chws_sp_c = field_sp
        elif st.chws_sp_c is None:
            st.chws_sp_c = self._initial_chws_sp(s)
        elif st.chws_sp_c is not None:
            st.chws_sp_c = min(
                max(float(st.chws_sp_c), self.cfg.chws_sp_min_c),
                self.cfg.chws_sp_max_c,
            )

        setattr(s, "chws_sp_c", st.chws_sp_c)
        setattr(s, "last_recommended_chws_sp_c", st.last_recommended_chws_sp_c)
        setattr(s, "last_chws_sp_action", st.last_chws_sp_action)
        setattr(s, "last_chws_sp_change_ts", st.last_chws_sp_change_ts)

        if (
            st.pending_chwst_target_c is not None
            and field_sp is not None
            and field_sp_source in lock_sync_sources
            and abs(float(field_sp) - float(st.pending_chwst_target_c)) <= 0.25
        ):
            confirmed_pending_reason = str(st.pending_chwst_reason or "")
            st.pending_chwst_target_c = None
            st.pending_chwst_reason = ""
            st.pending_chwst_executable_hold_c = None
            if confirmed_pending_reason != "one_large_mild_overload_lower_first":
                st.chwst_upstage_deferred_bucket = -1
                st.chwst_upstage_deferred_reason = ""
                st.chwst_upstage_deferred_target_c = None
                st.chwst_upstage_deferral_active = False

    @staticmethod
    def _chwst_operating_day_id(ts: int) -> str:
        shifted = datetime.fromtimestamp(
            int(ts) - 8 * 3600,
            ZoneInfo("Asia/Hong_Kong"),
        )
        return shifted.date().isoformat()

    def _prepare_chwst_daily_limits(
        self,
        s: Sensors,
        st: SupervisorState,
    ) -> None:
        cycle_id = self._chwst_operating_day_id(int(s.ts))
        if st.chwst_daily_cycle_id == cycle_id:
            return
        st.chwst_daily_cycle_id = cycle_id
        st.chwst_daily_lower_done = False
        st.chwst_daily_raise_done = False
        st.chwst_daily_safety_lock_7 = False

    @staticmethod
    def _record_chwst_daily_transition(
        st: SupervisorState,
        *,
        from_c: float,
        to_c: float,
        reason: str,
    ) -> None:
        if str(reason) == "inherit_field_8":
            return
        from_is_high = float(from_c) >= 7.5
        to_is_high = float(to_c) >= 7.5
        if from_is_high == to_is_high:
            return
        if to_is_high:
            st.chwst_daily_raise_done = True
            return
        st.chwst_daily_lower_done = True
        if st.chwst_daily_raise_done and "safety" in str(reason):
            st.chwst_daily_safety_lock_7 = True

    def _guard_chwst_raise_candidate(
        self,
        s: Sensors,
        st: SupervisorState,
        candidate_c: float,
        reason: str,
        stable_sp_c: float | None = None,
    ) -> tuple[float, str]:
        if stable_sp_c is None:
            stable_sp_c = st.last_recommended_chws_sp_c
        if stable_sp_c is None:
            stable_sp_c = getattr(s, "field_chws_sp_c", None)
        if stable_sp_c is None:
            stable_sp_c = st.chws_sp_c
        if stable_sp_c is None or candidate_c <= float(stable_sp_c):
            st.chwst_raise_votes = 0
            return candidate_c, reason

        if str(getattr(s, "chwr_quality", "unavailable")) != "good":
            st.chwst_raise_votes = 0
            held_stable_c = min(
                max(float(stable_sp_c), self.cfg.chws_sp_min_c),
                self.cfg.chws_sp_max_c,
            )
            return held_stable_c, "raise_blocked_degraded_chwr"

        if st.chwst_daily_safety_lock_7:
            st.chwst_raise_votes = 0
            return float(stable_sp_c), "raise_blocked_safety_lock_7"
        if st.chwst_daily_raise_done and float(stable_sp_c) < 7.5:
            st.chwst_raise_votes = 0
            return float(stable_sp_c), "raise_blocked_daily_limit"
        remaining_s = hold_remaining_s(
            int(s.ts), st.chwst_transition_ts, self.cfg.chwst_min_dwell_s
        )
        if remaining_s > 0:
            st.chwst_raise_votes = 0
            if (
                st.chwst_transition_from_c is not None
                and st.chwst_transition_to_c is not None
                and float(st.chwst_transition_from_c) < 7.5
                and float(st.chwst_transition_to_c) >= 7.5
            ):
                return float(stable_sp_c), "hold_recent_raise"
            return float(stable_sp_c), "raise_blocked_by_bidirectional_hold"

        st.chwst_raise_votes, confirmed = advance_confirmation(
            st.chwst_raise_votes,
            True,
            self.cfg.chwst_transition_confirmations,
        )
        if not confirmed:
            return float(stable_sp_c), "raise_waiting_confirmation"
        st.chwst_raise_votes = 0
        return candidate_c, reason

    def _effective_chwst_lock(
        self,
        s: Sensors,
        st: SupervisorState,
    ) -> tuple[int, str, int]:
        candidates = [
            (int(st.chwst_manual_field_reported_ts or -1), "manual_field_report"),
            (int(st.chwst_field_transition_ts or -1), "field_transition"),
            (
                int(st.chwst_recommendation_change_ts or -1),
                "recommendation_change",
            ),
        ]
        valid = [
            (ts, source)
            for ts, source in candidates
            if 0 <= ts <= int(s.ts)
        ]
        if not valid:
            return -1, "", 0
        anchor_ts = max(ts for ts, _ in valid)
        sources = [source for ts, source in valid if ts == anchor_ts]
        remaining_s = hold_remaining_s(
            int(s.ts),
            anchor_ts,
            self.cfg.chwst_min_dwell_s,
        )
        return anchor_ts, "+".join(sources), remaining_s

    @staticmethod
    def _capacity_tier_weight(value: str) -> int:
        return {
            CapacityTier.ONE_LARGE.value: 1,
            CapacityTier.LARGE_SMALL.value: 2,
            CapacityTier.TWO_LARGE.value: 3,
        }.get(str(value), 0)

    def _apply_one_large_capacity_pressure_relief(
        self,
        *,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
        current_tier: str,
        target_tier: str,
    ) -> bool:
        """Apply one auditable CHWST step without authorizing a later upstage."""
        waiting = (
            str(current_tier) == CapacityTier.ONE_LARGE.value
            and str(target_tier) == CapacityTier.ONE_LARGE.value
            and st.staging_reason
            == "hold_one_large_capacity_waiting_temperature_pressure"
        )
        if not waiting:
            if st.one_large_capacity_relief_active:
                cmd.notes.append(
                    "CapacityGate: clear one-large capacity relief because "
                    f"staging_reason={st.staging_reason or 'none'}"
                )
            st.one_large_capacity_relief_active = False
            st.one_large_capacity_relief_target_c = None
            if st.pending_chwst_reason == "one_large_capacity_pressure_relief":
                st.pending_chwst_target_c = None
                st.pending_chwst_reason = ""
                st.pending_chwst_executable_hold_c = None
            if st.chwst_upstage_deferred_reason == "one_large_mild_overload_lower_first":
                st.chwst_upstage_deferral_active = False
                st.chwst_upstage_deferred_reason = ""
                st.chwst_upstage_deferred_target_c = None
                st.chwst_upstage_deferred_bucket = -1
            return False

        # Old persisted lower-first state must never become a load-only WCC4 start.
        if st.chwst_upstage_deferred_reason == "one_large_mild_overload_lower_first":
            st.chwst_upstage_deferral_active = False
            st.chwst_upstage_deferred_reason = ""
            st.chwst_upstage_deferred_target_c = None
            st.chwst_upstage_deferred_bucket = -1

        if (
            s.chwr_c is None
            or str(getattr(s, "chwr_quality", "unavailable")) != "good"
        ):
            cmd.notes.append(
                "CapacityGate: CHWR unavailable/degraded; hold one large and "
                "waiting_temperature_pressure"
            )
            return False

        field_sp_c = getattr(s, "field_chws_sp_c", None)
        field_sp_source = str(getattr(s, "field_chws_sp_source", "") or "")
        if (
            field_sp_c is None
            or field_sp_source not in {"configured_point", "manual_current_config"}
        ):
            cmd.notes.append(
                "CapacityGate: field CHWST source unreliable; hold one large and "
                "waiting_temperature_pressure"
            )
            return False

        if st.one_large_capacity_relief_active:
            target_sp_c = st.one_large_capacity_relief_target_c
            if target_sp_c is not None:
                cmd.chws_sp_c = float(target_sp_c)
                st.chwst_window_target_c = float(target_sp_c)
                st.chws_sp_c = float(target_sp_c)
                st.last_recommended_chws_sp_c = float(target_sp_c)
                if abs(float(field_sp_c) - float(target_sp_c)) >= 0.25:
                    st.pending_chwst_target_c = float(target_sp_c)
                    st.pending_chwst_reason = "one_large_capacity_pressure_relief"
                cmd.notes.append(
                    "CapacityGate: one-large CHWST capacity relief already used; "
                    "hold one large and waiting_temperature_pressure"
                )
            return False

        reliable_field_sp_c = self._normalize_chwst_target(float(field_sp_c))
        if reliable_field_sp_c <= self.cfg.chws_sp_min_c:
            cmd.notes.append(
                "CapacityGate: field CHWST already at minimum; hold one large and "
                "waiting_temperature_pressure"
            )
            return False

        target_sp_c = self._step_chwst_target(
            reliable_field_sp_c,
            self.cfg.chws_sp_min_c,
        )
        previous_stable_c = st.last_recommended_chws_sp_c
        cmd.chws_sp_c = target_sp_c
        st.chwst_window_target_c = target_sp_c
        st.chws_sp_c = target_sp_c
        st.last_recommended_chws_sp_c = target_sp_c
        st.chwst_window_reason = "one_large_capacity_pressure_relief"
        st.last_chws_sp_action = "one_large_capacity_pressure_relief"
        st.pending_chwst_target_c = target_sp_c
        st.pending_chwst_reason = "one_large_capacity_pressure_relief"
        st.pending_chwst_executable_hold_c = None
        st.one_large_capacity_relief_active = True
        st.one_large_capacity_relief_target_c = target_sp_c
        if abs(reliable_field_sp_c - target_sp_c) >= 0.5:
            st.chwst_transition_ts = int(s.ts)
            st.chwst_transition_from_c = reliable_field_sp_c
            st.chwst_transition_to_c = target_sp_c
        if (
            previous_stable_c is not None
            and abs(float(previous_stable_c) - target_sp_c) >= 0.5
        ):
            st.chwst_recommendation_change_ts = int(s.ts)
        cmd.notes.append(
            "CHWSSP: one-large capacity relief applied once "
            f"risk={float(st.staging_risk_load_kw):.1f}kW -> {target_sp_c:.1f}C; "
            "waiting_temperature_pressure"
        )
        return True

    def _apply_mild_weather_lower_first(
        self,
        *,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
    ) -> bool:
        if st.staging_reason != "hold_mild_weather_lower_chwst_first":
            return False
        if cmd.chiller_start or cmd.chiller_stop:
            return False
        field_sp_c = getattr(s, "field_chws_sp_c", None)
        source = str(getattr(s, "field_chws_sp_source", "") or "")
        if (
            field_sp_c is None
            or source not in {"configured_point", "manual_current_config"}
            or float(field_sp_c) <= self.cfg.chws_sp_min_c
        ):
            cmd.notes.append("CHWSSP: mild_weather_lower_first unavailable")
            return False
        target_c = self._step_chwst_target(
            float(field_sp_c), self.cfg.chws_sp_min_c
        )
        previous_c = st.last_recommended_chws_sp_c
        cmd.chws_sp_c = target_c
        st.chwst_window_target_c = target_c
        st.chwst_window_reason = "mild_weather_lower_first"
        st.chws_sp_c = target_c
        st.last_recommended_chws_sp_c = target_c
        st.last_chws_sp_action = "mild_weather_lower_first"
        st.pending_chwst_target_c = target_c
        st.pending_chwst_reason = "mild_weather_lower_first"
        st.pending_chwst_executable_hold_c = None
        if abs(float(field_sp_c) - target_c) >= 0.5:
            st.chwst_transition_ts = int(s.ts)
            st.chwst_transition_from_c = float(field_sp_c)
            st.chwst_transition_to_c = target_c
        if previous_c is not None and abs(float(previous_c) - target_c) >= 0.5:
            st.chwst_recommendation_change_ts = int(s.ts)
        cmd.notes.append(
            f"CHWSSP: mild_weather_lower_first {float(field_sp_c):.1f}C"
            f" -> {target_c:.1f}C"
        )
        return True

    def _arbitrate_chiller_and_chwst(
        self,
        *,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
        current_tier: str,
        target_tier: str,
        previous_recommended_chws_sp_c: float | None = None,
        force_immediate_upstage: bool = False,
    ) -> str:
        """Allow only one action class per hourly control cycle."""
        has_chiller_action = bool(cmd.chiller_start or cmd.chiller_stop)
        field_sp_c = getattr(s, "field_chws_sp_c", None)
        field_sp_source = str(getattr(s, "field_chws_sp_source", "") or "")
        if (
            field_sp_source == "state_fallback"
        ):
            if (
                st.pending_chwst_target_c is not None
                and st.last_field_chws_sp_c is not None
            ):
                field_sp_c = float(st.last_field_chws_sp_c)
            elif previous_recommended_chws_sp_c is not None:
                field_sp_c = float(previous_recommended_chws_sp_c)
            elif st.last_recommended_chws_sp_c is not None:
                field_sp_c = float(st.last_recommended_chws_sp_c)
        if (
            not has_chiller_action
            and st.pending_chwst_target_c is not None
            and cmd.chws_sp_c is not None
            and float(cmd.chws_sp_c) >= 7.5
        ):
            st.pending_chwst_target_c = None
            st.pending_chwst_reason = ""
            st.pending_chwst_executable_hold_c = None
            if not st.chwst_upstage_deferral_active:
                st.chwst_upstage_deferred_bucket = -1
        if not has_chiller_action or field_sp_c is None or cmd.chws_sp_c is None:
            return "none"

        field_sp_c = float(field_sp_c)
        requested_sp_c = float(cmd.chws_sp_c)
        is_upstage = (
            self._capacity_tier_weight(target_tier)
            > self._capacity_tier_weight(current_tier)
        )
        if (
            is_upstage
            and force_immediate_upstage
            and st.chwst_upstage_deferral_active
            and st.chwst_upstage_deferred_reason
            == "one_large_mild_overload_lower_first"
        ):
            st.chwst_upstage_deferral_active = False
            st.chwst_upstage_deferred_reason = ""
            st.chwst_upstage_deferred_target_c = None
            st.chwst_upstage_deferred_bucket = -1
            cmd.notes.append(
                "ActionInterlock: clear stale one_large lower-first deferral "
                "for forced immediate upstage"
            )
        requested_reason = str(st.last_chws_sp_action or "safety_lowered")
        active_target_c = st.chwst_upstage_deferred_target_c
        consume_active_deferral = (
            is_upstage
            and st.chwst_upstage_deferral_active
            and active_target_c is not None
            and abs(requested_sp_c - float(active_target_c)) < 0.25
            and requested_reason == st.chwst_upstage_deferred_reason
        )
        if consume_active_deferral:
            consumed_reason = st.chwst_upstage_deferred_reason
            consumed_target_c = float(active_target_c)
            st.chwst_upstage_deferral_active = False
            st.chwst_upstage_deferred_reason = ""
            st.chwst_upstage_deferred_target_c = None
            cmd.notes.append(
                "ActionInterlock: consume prior CHWST upstage deferral "
                f"reason={consumed_reason} target={consumed_target_c:.1f}C"
            )

        if abs(requested_sp_c - field_sp_c) < 0.5:
            return "none"

        is_lowering = requested_sp_c <= field_sp_c - 0.5
        current_bucket = int(s.ts) // int(self.cfg.hour_s)

        if (
            is_upstage
            and is_lowering
            and not consume_active_deferral
            and not force_immediate_upstage
        ):
            requested_start = list(cmd.chiller_start)
            requested_stop = list(cmd.chiller_stop)
            cmd.chiller_start = []
            cmd.chiller_stop = []
            st.pending_chwst_target_c = self._normalize_chwst_target(requested_sp_c)
            st.pending_chwst_reason = requested_reason
            st.pending_chwst_executable_hold_c = None
            st.chwst_upstage_deferred_bucket = current_bucket
            st.chwst_upstage_deferred_reason = requested_reason
            st.chwst_upstage_deferred_target_c = st.pending_chwst_target_c
            st.chwst_upstage_deferral_active = True
            cmd.notes.append(
                "ActionInterlock: CHWST lowering has priority; defer chiller upstage "
                f"one cycle start={requested_start}, stop={requested_stop}"
            )
            return "defer_upstage_for_chwst"

        if is_lowering:
            pending_target_c = self._normalize_chwst_target(requested_sp_c)
            pending_target_changed = (
                st.pending_chwst_target_c is None
                or abs(float(st.pending_chwst_target_c) - pending_target_c) >= 0.25
            )
            st.pending_chwst_target_c = pending_target_c
            if (
                pending_target_changed
                or force_immediate_upstage
                or not st.pending_chwst_reason
            ):
                st.pending_chwst_reason = str(st.last_chws_sp_action or "safety_lowered")

        cmd.chws_sp_c = field_sp_c
        st.chws_sp_c = field_sp_c
        st.pending_chwst_executable_hold_c = field_sp_c
        if is_upstage and force_immediate_upstage:
            st.last_chws_sp_action = "hold_chwst_target_for_forced_upstage"
            cmd.notes.append(
                "ActionInterlock: forced immediate upstage; preserve CHWST target "
                f"{requested_sp_c:.1f}C and hold executable CHWST at field value "
                f"{field_sp_c:.1f}C this hour"
            )
        else:
            st.last_chws_sp_action = "hold_chwst_deferred_for_chiller_action"
            cmd.notes.append(
                "ActionInterlock: chiller action has priority; hold CHWST at "
                f"field value {field_sp_c:.1f}C and reassess next hour"
            )
        return "hold_chwst_for_chiller"

    def _estimate_chwr_after_chws_raise(
        self,
        s: Sensors,
        step_c: float | None = None,
    ) -> tuple[float | None, float | None, float | None]:
        if s.chws_c is None or s.chwr_c is None or s.load_kw is None:
            return None, None, None
        if s.load_kw <= 0:
            return None, None, None

        pred_seq = [
            float(value)
            for value in (s.load_pred_seq_kw or [])
            if value is not None
        ]
        if not pred_seq:
            return None, None, None

        future_peak_kw = max(pred_seq)
        load_ratio = max(1.0, future_peak_kw / float(s.load_kw))
        current_delta_t = max(0.0, float(s.chwr_c) - float(s.chws_c))
        estimated_chwr = (
            float(s.chws_c)
            + float(step_c if step_c is not None else self.cfg.chws_sp_step_c)
            + current_delta_t * load_ratio
        )
        return estimated_chwr, future_peak_kw, load_ratio

    def _estimate_chwr_at_current_chws(
        self,
        s: Sensors,
        horizon_s: int = 2 * 3600,
    ) -> tuple[float | None, float | None, float | None]:
        if s.chws_c is None or s.chwr_c is None or s.load_kw is None:
            return None, None, None
        current_load_kw = float(s.load_kw)
        if current_load_kw <= 0:
            return None, None, None

        future_peak_kw = self._forecast_future_peak_kw_for_horizon(s, horizon_s)
        if future_peak_kw is None:
            return None, None, None

        load_ratio = max(1.0, float(future_peak_kw) / current_load_kw)
        current_delta_t_c = max(0.0, float(s.chwr_c) - float(s.chws_c))
        estimated_chwr_c = float(s.chws_c) + current_delta_t_c * load_ratio
        return estimated_chwr_c, float(future_peak_kw), load_ratio

    def _forecast_peak_utilization_for_current_units(
        self,
        s: Sensors,
    ) -> tuple[float | None, float | None, float | None]:
        current_units = self._current_units(s)
        effective_capacity = self._effective_capacity_for_units(current_units)
        if effective_capacity <= 0:
            return None, None, None
        forecast_peak = self._forecast_peak_kw(s)
        if forecast_peak <= 0:
            return None, None, effective_capacity
        return forecast_peak / effective_capacity, forecast_peak, effective_capacity

    def _chwr_delta_from_previous_sample(
        self,
        s: Sensors,
        st: SupervisorState,
    ) -> float | None:
        previous_chwr = st.chiller_state.last_chwr_c
        if s.chwr_c is None or previous_chwr is None or st.chiller_state.last_ts is None:
            return None
        return float(s.chwr_c) - float(previous_chwr)

    def _evaluate_night_raise_to_8(
        self,
        s: Sensors,
        st: SupervisorState,
        *,
        cool_mode: bool,
        stable_target_c: float | None = None,
    ) -> tuple[float, str, float | None]:
        retained_target_c = self._normalize_chwst_target(
            stable_target_c
            if stable_target_c is not None
            else self.cfg.chws_sp_min_c
        )
        current_chwr_c = float(s.chwr_c) if s.chwr_c is not None else None
        if (
            current_chwr_c is None
            or current_chwr_c >= self.cfg.chwst_night_raise_chwr_max_c
        ):
            return (
                retained_target_c,
                "night_raise_blocked_current_chwr",
                None,
            )

        estimated_chwr_ceiling_c = (
            self.cfg.chwst_night_cool_raise_estimated_chwr_max_c
            if cool_mode
            else self.cfg.chwst_night_hot_raise_estimated_chwr_max_c
        )
        previous_chwr_c = st.chiller_state.last_chwr_c
        if previous_chwr_c is None or current_chwr_c > float(previous_chwr_c):
            return (
                retained_target_c,
                "night_raise_blocked_chwr_trend",
                None,
            )

        return self._select_safe_raise_target(
            s,
            retained_target_c,
            estimated_chwr_ceiling_c,
            inclusive=True,
            safe_reason_8="night_low_chwr_safe_raise_to_8",
            safe_reason_7_5="night_low_chwr_safe_raise_to_7_5",
            blocked_reason="night_raise_blocked_estimated_chwr",
        )

    def _select_safe_raise_target(
        self,
        s: Sensors,
        stable_target_c: float,
        estimated_chwr_limit_c: float,
        *,
        inclusive: bool,
        safe_reason_8: str,
        safe_reason_7_5: str,
        blocked_reason: str,
    ) -> tuple[float, str, float | None]:
        retained_target_c = self._normalize_chwst_target(stable_target_c)
        upper_c = min(float(self.cfg.chws_sp_max_c), 8.0)
        if retained_target_c >= upper_c:
            return retained_target_c, safe_reason_8, None
        candidates: list[tuple[float, float, str]] = []
        if retained_target_c < upper_c:
            candidates.append((upper_c, upper_c - retained_target_c, safe_reason_8))
        half_step_target_c = min(retained_target_c + 0.5, upper_c)
        if retained_target_c < half_step_target_c < upper_c:
            candidates.append(
                (half_step_target_c, half_step_target_c - retained_target_c, safe_reason_7_5)
            )

        last_estimate_c: float | None = None
        for target_c, step_c, reason in candidates:
            estimated_chwr_c, _, _ = self._estimate_chwr_after_chws_raise(
                s,
                step_c=step_c,
            )
            last_estimate_c = estimated_chwr_c
            if estimated_chwr_c is None:
                continue
            safe = (
                estimated_chwr_c <= estimated_chwr_limit_c
                if inclusive
                else estimated_chwr_c < estimated_chwr_limit_c
            )
            if safe:
                return target_c, reason, estimated_chwr_c

        return retained_target_c, blocked_reason, last_estimate_c

    def _evaluate_daytime_retry_to_8(
        self,
        s: Sensors,
        *,
        cool_mode: bool,
        stable_target_c: float | None = None,
    ) -> tuple[float, str, float | None]:
        retained_target_c = self._normalize_chwst_target(
            stable_target_c
            if stable_target_c is not None
            else self.cfg.chws_sp_min_c
        )
        if cool_mode:
            return self._select_safe_raise_target(
                s,
                retained_target_c,
                self.cfg.chwst_window_estimated_chwr_limit_c,
                inclusive=False,
                safe_reason_8="cool_mode_safe_retry_raise_to_8",
                safe_reason_7_5="cool_mode_safe_retry_raise_to_7_5",
                blocked_reason="cool_mode_retry_blocked_estimated_chwr",
            )
        else:
            return self._select_safe_raise_target(
                s,
                retained_target_c,
                self.cfg.chwst_daytime_hot_raise_estimated_chwr_max_c,
                inclusive=True,
                safe_reason_8="hot_mode_safe_retry_raise_to_8",
                safe_reason_7_5="hot_mode_safe_retry_raise_to_7_5",
                blocked_reason="hot_mode_retry_blocked_estimated_chwr",
            )

    def _apply_chws_sp_strategy(
        self,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
        stage_change_considered: bool,
        load_utilization: float | None = None,
        *,
        capacity_upstage_executed: bool = False,
    ) -> None:
        if self.cfg.chwst_window_strategy_enabled:
            self._apply_chwst_window_strategy(
                s,
                st,
                cmd,
                capacity_upstage_executed=capacity_upstage_executed,
            )
            return

        if st.chws_sp_c is None:
            st.chws_sp_c = self._initial_chws_sp(s)
            st.last_recommended_chws_sp_c = st.chws_sp_c
            st.last_chws_sp_action = "initialized_from_current_chws"
        else:
            st.chws_sp_c = min(max(float(st.chws_sp_c), self.cfg.chws_sp_min_c), self.cfg.chws_sp_max_c)
            if st.last_recommended_chws_sp_c is None:
                st.last_recommended_chws_sp_c = st.chws_sp_c

        if st.chws_sp_c is None:
            cmd.chws_sp_c = None
            st.last_chws_sp_action = "hold_no_current_chws"
            cmd.notes.append("CHWSSP: hold(no_current_chws)")
            return

        cmd.chws_sp_c = float(st.chws_sp_c)
        st.last_recommended_chws_sp_c = cmd.chws_sp_c
        if s.chwr_c is None:
            st.last_chws_sp_action = "hold_no_chwr"
            cmd.notes.append(f"CHWSSP: hold({st.chws_sp_c:.1f}C,no_chwr)")
            return

        now = int(s.ts)
        chwr = float(s.chwr_c)
        current_chwr_quality_good = (
            str(getattr(s, "chwr_quality", "unavailable")) == "good"
        )
        in_lock = (
            st.last_chws_sp_change_ts >= 0
            and (now - st.last_chws_sp_change_ts) < self.cfg.chws_sp_change_lock_s
            and (
                self.cfg.record_recommended_chws_sp_change
                or st.last_chws_sp_change_source == "field"
            )
        )
        in_capacity_downshift_raise_lock = (
            st.last_capacity_downshift_ts >= 0
            and (now - st.last_capacity_downshift_ts) < self.cfg.capacity_downshift_raise_lock_s
        )
        staging_active = (
            stage_change_considered
            or bool(cmd.chiller_start)
            or bool(cmd.chiller_stop)
        )
        chwr_delta_c = (
            self._chwr_delta_from_previous_sample(s, st)
            if current_chwr_quality_good
            else None
        )
        chwr_rising_for_sp = (
            chwr_delta_c is not None
            and chwr_delta_c > self.cfg.chws_sp_chwr_rise_min_delta_c
        )
        if chwr_rising_for_sp:
            st.chws_sp_chwr_rise_votes += 1
        else:
            st.chws_sp_chwr_rise_votes = 0

        def set_sp(new_sp: float, action: str) -> None:
            clipped = min(max(new_sp, self.cfg.chws_sp_min_c), self.cfg.chws_sp_max_c)
            recommended_sp = round(clipped, 2)
            cmd.chws_sp_c = recommended_sp
            st.last_recommended_chws_sp_c = recommended_sp
            st.chws_sp_raise_votes = 0
            st.chws_sp_lower_votes = 0
            st.chws_sp_chwr_rise_votes = 0
            st.last_chws_sp_action = action
            if self.cfg.record_recommended_chws_sp_change:
                st.last_chws_sp_change_ts = int(s.ts)
                st.last_chws_sp_change_source = "recommendation"
            else:
                if st.last_chws_sp_change_source != "field":
                    st.last_chws_sp_change_ts = -1
                st.last_chws_sp_change_source = "recommendation"
            cmd.notes.append(f"CHWSSP: {action} -> {recommended_sp:.1f}C")

        def hold(action: str, note: str) -> None:
            st.last_chws_sp_action = action
            cmd.notes.append(note)

        if (
            current_chwr_quality_good
            and chwr >= self.cfg.chws_sp_immediate_lower_chwr_c
        ):
            set_sp(self.cfg.chws_sp_min_c, "lower_immediate_high_chwr")
            return

        if current_chwr_quality_good and chwr > self.cfg.chws_sp_lower_chwr_over_c:
            if st.chws_sp_c <= self.cfg.chws_sp_min_c:
                st.chws_sp_lower_votes = 0
                st.chws_sp_raise_votes = 0
                hold(
                    "hold_lower_at_min_sp",
                    f"CHWSSP: hold(lower_at_min_sp {st.chws_sp_c:.1f}C,"
                    f" chwr={chwr:.2f}C)",
                )
                return
            set_sp(st.chws_sp_c - self.cfg.chws_sp_step_c, "lower_chwr_over_13")
            return

        if current_chwr_quality_good and chwr >= self.cfg.chws_sp_lower_chwr_min_c:
            st.chws_sp_lower_votes += 1
            st.chws_sp_raise_votes = 0
            if st.chws_sp_lower_votes >= self.cfg.chws_sp_lower_confirm_hours and not in_lock:
                set_sp(st.chws_sp_c - self.cfg.chws_sp_step_c, "lower_chwr_high")
                return
            hold(
                "hold_lower_check",
                f"CHWSSP: hold(lower_check {st.chws_sp_lower_votes}/{self.cfg.chws_sp_lower_confirm_hours},"
                f" chwr={chwr:.2f}C)",
            )
            return

        if (
            st.chws_sp_chwr_rise_votes >= self.cfg.chws_sp_lower_chwr_rising_confirm_hours
            and not in_lock
            and st.chws_sp_c > self.cfg.chws_sp_min_c
        ):
            set_sp(st.chws_sp_c - self.cfg.chws_sp_step_c, "lower_chwr_rising")
            cmd.notes[-1] = (
                f"CHWSSP: lower_chwr_rising -> {cmd.chws_sp_c:.1f}C "
                f"(rise_votes={self.cfg.chws_sp_lower_chwr_rising_confirm_hours},"
                f" delta={chwr_delta_c:.2f}C)"
            )
            return

        if chwr <= self.cfg.chws_sp_raise_chwr_max_c:
            st.chws_sp_lower_votes = 0
            if chwr_rising_for_sp:
                st.chws_sp_raise_votes = 0
                hold(
                    "hold_raise_blocked_by_chwr_rising",
                    "CHWSSP: hold(raise_blocked_by_chwr_rising "
                    f"delta={chwr_delta_c:.2f}C,"
                    f" votes={st.chws_sp_chwr_rise_votes}/"
                    f"{self.cfg.chws_sp_lower_chwr_rising_confirm_hours})",
                )
                return
            forecast_util, forecast_peak_kw, effective_capacity_kw = (
                self._forecast_peak_utilization_for_current_units(s)
            )
            high_current_util = (
                load_utilization is not None
                and load_utilization >= self.cfg.chws_sp_raise_util_max
            )
            high_forecast_util = (
                forecast_util is not None
                and forecast_util >= self.cfg.chws_sp_raise_util_max
            )
            high_util_raise = high_current_util or high_forecast_util
            allow_high_util_soft_raise_check = (
                high_util_raise
                and chwr <= self.cfg.chws_sp_raise_high_util_bypass_chwr_max_c
            )
            if high_util_raise and not allow_high_util_soft_raise_check:
                st.chws_sp_raise_votes = 0
                if high_current_util:
                    hold(
                        "hold_raise_blocked_by_high_util",
                        f"CHWSSP: hold(raise_blocked_by_high_util util={load_utilization:.3f})",
                    )
                else:
                    hold(
                        "hold_raise_blocked_by_forecast_high_util",
                        "CHWSSP: hold(raise_blocked_by_forecast_high_util "
                        f"util={forecast_util:.3f},"
                        f" peak_load={forecast_peak_kw:.1f}kW,"
                        f" effective_capacity={effective_capacity_kw:.1f}kW)",
                    )
                return
            if staging_active:
                st.chws_sp_raise_votes = 0
                hold(
                    "hold_raise_blocked_by_chiller_stage_activity",
                    "CHWSSP: hold(raise_blocked_by_chiller_stage_activity)",
                )
                return
            if st.chws_sp_c >= self.cfg.chws_sp_max_c:
                st.chws_sp_raise_votes = 0
                hold(
                    "hold_raise_at_max_sp",
                    f"CHWSSP: hold(raise_at_max_sp {st.chws_sp_c:.1f}C)",
                )
                return
            if in_lock:
                remaining = (self.cfg.chws_sp_change_lock_s - (now - st.last_chws_sp_change_ts)) / 3600.0
                st.chws_sp_raise_votes = 0
                hold("hold_raise_locked", f"CHWSSP: hold(raise_locked {remaining:.1f}h)")
                return
            if in_capacity_downshift_raise_lock:
                remaining = (
                    self.cfg.capacity_downshift_raise_lock_s
                    - (now - st.last_capacity_downshift_ts)
                ) / 3600.0
                st.chws_sp_raise_votes = 0
                hold(
                    "hold_raise_locked_after_capacity_downshift",
                    "CHWSSP: hold(capacity_downshift_raise_lock "
                    f"{remaining:.1f}h)",
                )
                return
            base_step = float(self.cfg.chws_sp_step_c)
            large_step = max(base_step, float(self.cfg.chws_sp_raise_large_step_c))
            candidate_steps = [base_step]
            if (
                not high_util_raise
                and chwr <= self.cfg.chws_sp_raise_large_chwr_max_c
                and large_step > base_step
            ):
                candidate_steps = [large_step, base_step]

            selected_step = None
            blocked_future = None
            for step_c in candidate_steps:
                clipped_sp = min(
                    max(st.chws_sp_c + step_c, self.cfg.chws_sp_min_c),
                    self.cfg.chws_sp_max_c,
                )
                actual_step_c = round(clipped_sp - st.chws_sp_c, 2)
                if actual_step_c <= 0:
                    continue
                future_chwr, future_peak_kw, future_load_ratio = self._estimate_chwr_after_chws_raise(
                    s,
                    actual_step_c,
                )
                future_chwr_limit = (
                    self.cfg.chws_sp_raise_high_util_bypass_future_chwr_limit_c
                    if high_util_raise
                    else self.cfg.chws_sp_raise_future_chwr_limit_c
                )
                if (
                    future_chwr is not None
                    and future_chwr >= future_chwr_limit
                ):
                    blocked_future = (future_chwr, future_peak_kw, future_load_ratio, actual_step_c)
                    continue
                selected_step = actual_step_c
                break

            if selected_step is None:
                st.chws_sp_raise_votes = 0
                future_chwr, future_peak_kw, future_load_ratio, blocked_step = (
                    blocked_future
                    if blocked_future is not None
                    else (None, None, None, None)
                )
                hold(
                    "hold_raise_blocked_by_future_chwr",
                    "CHWSSP: hold(raise_blocked_by_future_chwr "
                    f"step={blocked_step:.1f}C,"
                    f" est={future_chwr:.2f}C,"
                    f" limit={self.cfg.chws_sp_raise_future_chwr_limit_c:.2f}C,"
                    f" peak_load={future_peak_kw:.1f}kW,"
                    f" ratio={future_load_ratio:.3f})",
                )
                return
            st.chws_sp_raise_votes += 1
            if st.chws_sp_raise_votes >= self.cfg.chws_sp_raise_confirm_hours:
                set_sp(st.chws_sp_c + selected_step, "raise_chwr_low")
                return
            hold(
                "hold_raise_check",
                f"CHWSSP: hold(raise_check {st.chws_sp_raise_votes}/{self.cfg.chws_sp_raise_confirm_hours},"
                f" chwr={chwr:.2f}C)",
            )
            return

        st.chws_sp_raise_votes = 0
        st.chws_sp_lower_votes = 0
        hold("hold_deadband", f"CHWSSP: hold(deadband,chwr={chwr:.2f}C,sp={st.chws_sp_c:.1f}C)")

    def _apply_chwst_window_strategy(
        self,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
        *,
        capacity_upstage_executed: bool = False,
    ) -> None:
        self._prepare_chwst_daily_limits(s, st)
        window = active_chwst_window(int(s.ts))
        is_new_window = st.chwst_window_id != window.window_id
        is_night_window = window.label == "21:00-next-day 08:00"
        previous_stable_target_c = st.last_recommended_chws_sp_c
        if previous_stable_target_c is None:
            previous_stable_target_c = st.chwst_window_target_c

        if is_new_window:
            forecast_p90_kw, sample_count = forecast_p90_for_window(
                getattr(s, "load_pred_24h_times_utc", None) or [],
                getattr(s, "load_pred_24h_seq_kw", None) or [],
                window,
            )
            units = self._current_units(s)
            effective_capacity_kw = self._effective_capacity_for_units(units)
            current_load_kw = float(s.load_kw) if s.load_kw is not None else None
            current_chws_c = float(s.chws_c) if s.chws_c is not None else None
            current_chwr_c = float(s.chwr_c) if s.chwr_c is not None else None
            field_sp_c = getattr(s, "field_chws_sp_c", None)
            if field_sp_c is None:
                field_sp_c = st.chws_sp_c
            field_target_c = self._normalize_chwst_target(
                field_sp_c if field_sp_c is not None else self.cfg.chws_sp_min_c
            )
            current_outdoor_c = (
                float(s.outdoor_temp_c) if s.outdoor_temp_c is not None else None
            )
            future_outdoor_peak_c = (
                float(s.outdoor_temp_2h_peak_c)
                if s.outdoor_temp_2h_peak_c is not None
                else None
            )
            cool_mode = (
                current_outdoor_c is not None
                and future_outdoor_peak_c is not None
                and current_outdoor_c < self.cfg.chwst_window_cool_mode_max_outdoor_c
                and future_outdoor_peak_c < self.cfg.chwst_window_cool_mode_max_outdoor_c
            )

            fallback_reason = None
            if forecast_p90_kw is None:
                fallback_reason = "fallback_missing_forecast"
            elif current_load_kw is None or current_load_kw <= 0:
                fallback_reason = "fallback_invalid_current_load"
            elif current_chws_c is None or current_chwr_c is None:
                fallback_reason = "fallback_missing_water_temperature"
            elif effective_capacity_kw <= 0:
                fallback_reason = "fallback_invalid_effective_capacity"

            if fallback_reason is not None:
                target_c = field_target_c
                capacity_utilization = None
                delta_t_c = (
                    max(0.0, current_chwr_c - current_chws_c)
                    if current_chws_c is not None and current_chwr_c is not None
                    else None
                )
                estimated_chwr_c = None
                reason = fallback_reason
            else:
                previous_chwr = st.chiller_state.last_chwr_c
                chwr_rising = (
                    previous_chwr is not None
                    and current_chwr_c is not None
                    and current_chwr_c > float(previous_chwr)
                )
                selection = select_window_chwst(
                    current_chws_c=current_chws_c,
                    current_chwr_c=current_chwr_c,
                    current_load_kw=current_load_kw,
                    forecast_p90_kw=forecast_p90_kw,
                    effective_capacity_kw=effective_capacity_kw,
                    chwr_rising=chwr_rising,
                    estimated_chwr_limit_c=self.cfg.chwst_window_estimated_chwr_limit_c,
                )
                capacity_utilization = selection.capacity_utilization
                delta_t_c = selection.current_delta_t_c
                estimated_chwr_c, _, _ = self._estimate_chwr_after_chws_raise(
                    s,
                    step_c=0.5,
                )
                target_c = field_target_c
                if field_target_c <= self.cfg.chws_sp_min_c:
                    if not cool_mode:
                        reason = "hot_mode_inherit_field_7"
                    else:
                        target_c, reason, estimated_chwr_c = self._select_safe_raise_target(
                            s,
                            field_target_c,
                            self.cfg.chwst_window_estimated_chwr_limit_c,
                            inclusive=False,
                            safe_reason_8="cool_mode_safe_raise_to_8",
                            safe_reason_7_5="cool_mode_safe_raise_to_7_5",
                            blocked_reason="cool_mode_raise_blocked_estimated_chwr",
                        )
                else:
                    reason = "inherit_field_8"

            if (
                is_night_window
                and field_target_c <= self.cfg.chws_sp_min_c
            ):
                target_c, reason, estimated_chwr_c = (
                    self._evaluate_night_raise_to_8(
                        s,
                        st,
                        cool_mode=cool_mode,
                        stable_target_c=(
                            previous_stable_target_c
                            if previous_stable_target_c is not None
                            else field_target_c
                        ),
                    )
                )

            st.chwst_window_id = window.window_id
            st.chwst_window_start_ts = window.start_ts
            st.chwst_window_end_ts = window.end_ts
            st.chwst_window_target_c = float(target_c)
            st.chwst_window_forecast_sample_count = int(sample_count)
            st.chwst_window_forecast_p90_kw = forecast_p90_kw
            st.chwst_window_units = sorted(units)
            st.chwst_window_effective_capacity_kw = (
                float(effective_capacity_kw) if effective_capacity_kw > 0 else None
            )
            st.chwst_window_capacity_utilization = capacity_utilization
            st.chwst_window_current_chws_c = current_chws_c
            st.chwst_window_current_chwr_c = current_chwr_c
            st.chwst_window_delta_t_c = delta_t_c
            st.chwst_window_current_load_kw = current_load_kw
            st.chwst_window_estimated_chwr_c = estimated_chwr_c
            st.chwst_window_reason = reason
            st.chwst_window_safety_ts = -1
            st.chwst_window_safety_reason = ""
            st.chwst_upstage_deferral_ts = -1
            st.chwst_upstage_deferral_window_id = ""
            st.chwst_upstage_deferral_reason = ""
        else:
            st.chwst_window_reason = "locked_existing_window"

        stored_target_c = (
            float(st.chwst_window_target_c)
            if st.chwst_window_target_c is not None
            else 8.0
        )
        current_target_c = self._normalize_chwst_target(stored_target_c)
        st.chwst_window_target_c = current_target_c
        if (
            is_night_window
            and current_target_c <= self.cfg.chws_sp_min_c
            and st.chwst_daily_raise_done
            and not st.chwst_daily_safety_lock_7
            and previous_stable_target_c is not None
            and float(previous_stable_target_c) > self.cfg.chws_sp_min_c
        ):
            current_target_c = self._normalize_chwst_target(previous_stable_target_c)
            st.chwst_window_target_c = current_target_c
            st.chwst_window_reason = "hold_stable_target_across_window"
        if (
            is_new_window
            and current_target_c > self.cfg.chws_sp_min_c
            and st.last_recommended_chws_sp_c is not None
            and float(st.last_recommended_chws_sp_c) >= 7.5
            and st.chwst_daily_raise_done
            and not st.chwst_daily_safety_lock_7
        ):
            st.chwst_window_reason = "hold_stable_target_across_window"
        target_was_above_min_before_retry = (
            current_target_c > self.cfg.chws_sp_min_c
        )
        current_chwr_c = float(s.chwr_c) if s.chwr_c is not None else None
        current_chwr_quality_good = (
            str(getattr(s, "chwr_quality", "unavailable")) == "good"
        )
        current_outdoor_c = (
            float(s.outdoor_temp_c) if s.outdoor_temp_c is not None else None
        )
        future_outdoor_peak_c = (
            float(s.outdoor_temp_2h_peak_c)
            if s.outdoor_temp_2h_peak_c is not None
            else None
        )
        cool_mode = (
            current_outdoor_c is not None
            and future_outdoor_peak_c is not None
            and current_outdoor_c < self.cfg.chwst_window_cool_mode_max_outdoor_c
            and future_outdoor_peak_c < self.cfg.chwst_window_cool_mode_max_outdoor_c
        )
        if (
            not is_new_window
            and is_night_window
            and current_target_c < min(self.cfg.chws_sp_max_c, 8.0)
            and (
                not st.chwst_window_safety_reason
                or st.chwst_transition_ts >= 0
            )
        ):
            retry_target_c, retry_reason, estimated_chwr_c = self._evaluate_night_raise_to_8(
                s,
                st,
                cool_mode=cool_mode,
                stable_target_c=current_target_c,
            )
            if retry_target_c > current_target_c:
                current_target_c = retry_target_c
                st.chwst_window_reason = retry_reason
            else:
                st.chwst_window_reason = retry_reason
            st.chwst_window_target_c = current_target_c
            st.chwst_window_estimated_chwr_c = estimated_chwr_c
        if (
            not is_new_window
            and not is_night_window
            and current_target_c < min(self.cfg.chws_sp_max_c, 8.0)
            and (
                not st.chwst_window_safety_reason
                or st.chwst_transition_ts >= 0
            )
        ):
            retry_target_c, retry_reason, estimated_chwr_c = self._evaluate_daytime_retry_to_8(
                s,
                cool_mode=cool_mode,
                stable_target_c=current_target_c,
            )
            if retry_target_c > current_target_c:
                current_target_c = retry_target_c
                st.chwst_window_reason = retry_reason
            else:
                st.chwst_window_reason = retry_reason
            st.chwst_window_target_c = current_target_c
            st.chwst_window_estimated_chwr_c = estimated_chwr_c
        field_sp_c = getattr(s, "field_chws_sp_c", None)
        if (
            not is_new_window
            and current_target_c > self.cfg.chws_sp_min_c
            and field_sp_c is not None
            and float(field_sp_c) < 7.5
            and not cool_mode
            and not is_night_window
            and target_was_above_min_before_retry
        ):
            current_target_c = self.cfg.chws_sp_min_c
            st.chwst_window_target_c = current_target_c
            st.chwst_window_reason = "hot_mode_migrated_legacy_default_to_field_7"
        is_raise_candidate = (
            current_target_c > self.cfg.chws_sp_min_c
            and "raise_to_" in st.chwst_window_reason
        )
        if is_raise_candidate:
            current_target_c, st.chwst_window_reason = self._guard_chwst_raise_candidate(
                s,
                st,
                current_target_c,
                st.chwst_window_reason,
                stable_sp_c=previous_stable_target_c,
            )
            previous_stable_c = previous_stable_target_c
            if previous_stable_c is None:
                previous_stable_c = field_target_c
            current_target_c = self._step_chwst_target(
                previous_stable_c,
                current_target_c,
            )
            st.chwst_window_target_c = current_target_c
        elif current_target_c <= self.cfg.chws_sp_min_c:
            st.chwst_raise_votes = 0
        if (
            st.chwst_daily_safety_lock_7
            and current_target_c > self.cfg.chws_sp_min_c
        ):
            current_target_c = self.cfg.chws_sp_min_c
            st.chwst_window_target_c = current_target_c
            st.chwst_window_reason = "hold_daily_safety_lock_7"
            st.chwst_raise_votes = 0
        lock_anchor_ts, lock_source, lock_remaining_s = self._effective_chwst_lock(
            s,
            st,
        )
        st.chwst_lock_anchor_ts = lock_anchor_ts
        st.chwst_lock_source = lock_source
        st.chwst_lock_remaining_s = lock_remaining_s
        st.chwst_lock_safety_override = False
        previous_recommended_c = st.last_recommended_chws_sp_c
        bidirectional_lock_held_high = False
        recommendation_lock_held_high = (
            lock_remaining_s > 0
            and "recommendation_change" in lock_source
            and previous_recommended_c is not None
            and float(previous_recommended_c) >= 7.5
        )
        if (
            lock_remaining_s > 0
            and previous_recommended_c is not None
            and abs(float(previous_recommended_c) - current_target_c) >= 0.5
        ):
            current_target_c = self._normalize_chwst_target(previous_recommended_c)
            st.chwst_window_target_c = current_target_c
            st.chwst_window_reason = "hold_bidirectional_dwell"
            st.chwst_raise_votes = 0
            st.chwst_lower_votes = 0
            bidirectional_lock_held_high = current_target_c >= 7.5
        if cool_mode:
            chwr_threshold_c = self.cfg.chwst_window_cool_chwr_threshold_c
        elif is_night_window:
            chwr_threshold_c = self.cfg.chwst_night_hot_chwr_threshold_c
        else:
            chwr_threshold_c = self.cfg.chwst_window_hot_chwr_threshold_c

        night_pressure = None
        if is_night_window and current_target_c > self.cfg.chws_sp_min_c:
            night_pressure = night_lower_pressure(
                "cool" if cool_mode else "hot",
                current_chwr_c if current_chwr_quality_good else None,
                (
                    self._chwr_delta_from_previous_sample(s, st)
                    if current_chwr_quality_good
                    else None
                ),
                self.cfg.chwst_night_hot_lower_chwr_c,
                self.cfg.chwst_night_cool_lower_chwr_c,
                self.cfg.chwst_night_rapid_rise_c,
            )
            st.chwst_pressure_reasons = list(night_pressure.reasons)
            st.chwst_pressure_threshold_c = night_pressure.threshold_c
            recent_raise_hold_active = (
                st.chwst_transition_from_c is not None
                and st.chwst_transition_to_c is not None
                and float(st.chwst_transition_from_c) < 7.5
                and float(st.chwst_transition_to_c) >= 7.5
                and hold_remaining_s(
                    int(s.ts),
                    st.chwst_transition_ts,
                    self.cfg.chwst_min_dwell_s,
                )
                > 0
            )
            rapid_rise_only_during_hold = (
                recent_raise_hold_active
                and night_pressure.active
                and "chwr_threshold" not in night_pressure.reasons
            )
            st.chwst_lower_votes, night_pressure_confirmed = advance_confirmation(
                st.chwst_lower_votes,
                night_pressure.active and not rapid_rise_only_during_hold,
                self.cfg.chwst_transition_confirmations,
            )
            if rapid_rise_only_during_hold:
                st.chwst_window_reason = "night_rapid_rise_warning_during_hold"
            elif night_pressure.active and not night_pressure_confirmed:
                st.chwst_window_reason = "night_pressure_waiting_confirmation"
        else:
            st.chwst_lower_votes = 0
            st.chwst_pressure_reasons = []
            st.chwst_pressure_threshold_c = None
            night_pressure_confirmed = False

        should_safety_lower = (
            current_chwr_quality_good
            and current_target_c > self.cfg.chws_sp_min_c
            and (
                night_pressure_confirmed
                if is_night_window
                else current_chwr_c is not None and current_chwr_c > chwr_threshold_c
            )
        )
        if should_safety_lower:
            if bidirectional_lock_held_high:
                st.chwst_lock_safety_override = True
            if (
                current_chwr_c is not None
                and current_chwr_c >= self.cfg.chws_sp_immediate_lower_chwr_c
            ):
                st.chwst_window_target_c = self.cfg.chws_sp_min_c
            else:
                st.chwst_window_target_c = self._step_chwst_target(
                    current_target_c,
                    self.cfg.chws_sp_min_c,
                )
            st.chwst_window_safety_ts = int(s.ts)
            st.chwst_window_safety_reason = (
                "night_water_temperature_pressure"
                if is_night_window
                else "high_chwr"
            )
            st.chwst_window_reason = "safety_lowered"
            st.chwst_lower_votes = 0

        current_target_c = float(st.chwst_window_target_c)
        if (
            not is_night_window
            and current_target_c > self.cfg.chws_sp_min_c
            and st.chwst_window_safety_ts != int(s.ts)
        ):
            estimated_chwr_at_8_c, _, _ = self._estimate_chwr_at_current_chws(s)
            if estimated_chwr_at_8_c is not None:
                st.chwst_window_estimated_chwr_c = estimated_chwr_at_8_c
            if (
                estimated_chwr_at_8_c is not None
                and estimated_chwr_at_8_c
                >= self.cfg.chwst_window_estimated_chwr_limit_c
            ):
                st.chwst_window_reason = (
                    "hold_bidirectional_dwell"
                    if recommendation_lock_held_high
                    else "forecast_chwr_high_hold_stable_target"
                )

        target_c = st.chwst_window_target_c
        if target_c is None:
            target_c = st.chws_sp_c if st.chws_sp_c is not None else self.cfg.chws_sp_min_c
        target_c = self._normalize_chwst_target(target_c)
        stable_field_c = getattr(s, "field_chws_sp_c", None)
        if stable_field_c is not None:
            stable_field_c = self._normalize_chwst_target(float(stable_field_c))
        if (
            bool(getattr(s, "terminal_raise_blocked", False))
            and stable_field_c is not None
            and target_c > stable_field_c
            and st.chwst_window_safety_ts != int(s.ts)
        ):
            target_c = stable_field_c
            st.chwst_window_reason = "terminal_near_hot_blocks_raise"
        elif (
            bool(getattr(s, "terminal_cold_request", False))
            and stable_field_c is not None
            and target_c >= stable_field_c
            and target_c < self.cfg.chws_sp_max_c
            and lock_remaining_s <= 0
            and not st.chwst_daily_safety_lock_7
            and st.chwst_window_safety_ts != int(s.ts)
            and current_chwr_quality_good
            and not capacity_upstage_executed
            and not (cmd.chiller_start or cmd.chiller_stop)
        ):
            candidate_c = min(stable_field_c + 0.5, self.cfg.chws_sp_max_c)
            estimated_chwr_c, _, _ = self._estimate_chwr_after_chws_raise(
                s, step_c=candidate_c - stable_field_c
            )
            if (
                estimated_chwr_c is not None
                and estimated_chwr_c < self.cfg.chwst_window_estimated_chwr_limit_c
            ):
                target_c = self._normalize_chwst_target(candidate_c)
                st.chwst_window_reason = "terminal_cold_safe_raise"
        elif (
            bool(getattr(s, "terminal_hot_request", False))
            and stable_field_c is not None
            and target_c >= stable_field_c
            and target_c > self.cfg.chws_sp_min_c
            and lock_remaining_s <= 0
            and not (cmd.chiller_start or cmd.chiller_stop)
        ):
            target_c = self._normalize_chwst_target(stable_field_c - 0.5)
            st.chwst_window_reason = "terminal_hot_lower"
        st.chwst_window_target_c = target_c
        if st.mild_weather_mode_active:
            load_values = [
                float(value)
                for value in (
                    s.load_kw,
                    st.staging_forecast_2h_peak_kw,
                )
                if value is not None
            ]
            if (
                load_values
                and max(load_values) > self.tier_policy_cfg.one_large_capacity_kw
            ):
                stable_c = getattr(s, "field_chws_sp_c", None)
                if stable_c is None:
                    stable_c = st.last_field_chws_sp_c
                if stable_c is None:
                    stable_c = st.chws_sp_c
                if stable_c is not None and target_c > float(stable_c):
                    target_c = self._normalize_chwst_target(stable_c)
                    st.chwst_window_target_c = target_c
                    st.chwst_window_reason = "mild_weather_high_load_raise_hold"
                    st.chwst_raise_votes = 0
        field_sp_c = getattr(s, "field_chws_sp_c", None)
        if field_sp_c is not None and abs(float(field_sp_c) - target_c) >= 0.5:
            transition_from_c = self._normalize_chwst_target(field_sp_c)
            if (
                st.chwst_transition_from_c != transition_from_c
                or st.chwst_transition_to_c != target_c
            ):
                st.chwst_transition_ts = int(s.ts)
                st.chwst_transition_from_c = transition_from_c
                st.chwst_transition_to_c = target_c
        previous_target_c = st.last_recommended_chws_sp_c
        if previous_target_c is None:
            previous_target_c = getattr(s, "field_chws_sp_c", None)
        if (
            previous_target_c is not None
            and abs(float(previous_target_c) - target_c) >= 0.5
        ):
            st.chwst_recommendation_change_ts = int(s.ts)
        st.chwst_window_target_c = target_c
        st.chws_sp_c = target_c
        st.last_recommended_chws_sp_c = target_c
        st.last_chws_sp_action = st.chwst_window_reason
        cmd.chws_sp_c = target_c
        cmd.notes.append(
            f"CHWSSP: window_lock {window.label} -> {target_c:.1f}C "
            f"reason={st.chwst_window_reason}"
        )

    def _record_capacity_downshift_raise_lock(
        self,
        s: Sensors,
        st: SupervisorState,
        cmd: Commands,
        target_units: set[str],
    ) -> None:
        current_tier = self._capacity_tier(self._current_units(s))
        target_tier = self._capacity_tier(target_units)
        if current_tier != "two_large" or target_tier != "large_small":
            return

        st.chws_sp_raise_votes = 0
        st.last_capacity_downshift_ts = int(s.ts)
        if st.last_chws_sp_action != "hold_chwst_deferred_for_chiller_action":
            st.last_chws_sp_action = "hold_raise_locked_after_capacity_downshift"
        cmd.notes.append(
            "CHWSSP: hold(capacity_downshift_raise_lock 1.0h)"
        )

    def step(self, s: Sensors, st: SupervisorState, dt_s: int = 900) -> Commands:
        """
        STRICT top-of-hour for chiller discrete control:
          - chiller start/stop only at hour boundary
        Between hours:
          - no new start/stop commands
          - pending chillers retried ONLY at next hour boundary
        """
        cmd = Commands()

        # 0) first update measured transitions for min on/off bookkeeping
        self._update_measured_switch_times(s, st)
        self._sync_chws_sp_to_sensors(s, st)

        # ---- strict top-of-hour trigger ----
        current_bucket = s.ts // self.cfg.hour_s
        do_hourly = (current_bucket != st.last_hour_bucket)

        if not do_hourly:
            cmd.chiller_start = []
            cmd.chiller_stop = []
            cmd.chws_sp_c = st.chws_sp_c
            cmd.notes.append("Hourly: hold (not top-of-hour)")

            self._accumulate_runtime(s, st, dt_s)
            if hasattr(self.chiller_seq, "update_trend_state"):
                self.chiller_seq.update_trend_state(s, st.chiller_state)
            return cmd

        # -----------------------------
        # Top-of-hour: do full decision
        # -----------------------------
        cmd.notes.append("Hourly: decision executed (top-of-hour)")
        st.last_hour_bucket = current_bucket

        st.mild_weather_mode_active = (
            next_mild_weather_mode(
                st.mild_weather_mode_active,
                s.outdoor_temp_c,
                s.outdoor_temp_2h_peak_c,
                self.tier_policy_cfg,
            )
            if self.cfg.mild_weather_overlay_enabled
            else False
        )
        cmd.notes.append(
            f"MildWeatherMode: active={str(st.mild_weather_mode_active).lower()} "
            f"outdoor={s.outdoor_temp_c}C peak2h={s.outdoor_temp_2h_peak_c}C"
        )

        self._normalize_chiller_runtime_state(s, st, cmd.notes)

        staging_state_snapshot = {
            "last_chiller_target_n": st.last_chiller_target_n,
            "pending_chiller_start": list(st.pending_chiller_start),
            "pending_chiller_stop": list(st.pending_chiller_stop),
            "confirmed_capacity_tier": st.confirmed_capacity_tier,
            "confirmed_target_units": list(st.confirmed_target_units),
            "capacity_tier_change_ts": st.capacity_tier_change_ts,
            "last_recommended_combo_units": list(st.last_recommended_combo_units),
            "last_recommended_combo_change_ts": st.last_recommended_combo_change_ts,
        }

        # 1) decide target count
        intent = self.chiller_seq.decide_count(s, st.chiller_state)
        n_on_now = len(self._current_units(s))
        raw_n_ch_target = intent.n_target
        required_capacity_tier = None
        policy_capacity_reference_kw = None
        policy_transition_changed = False
        policy_source_capacity_tier = None
        if self.cfg.three_period_staging_enabled:
            (
                raw_n_ch_target,
                required_capacity_tier,
                policy_capacity_reference_kw,
                policy_transition_changed,
                policy_source_capacity_tier,
            ) = self._apply_three_period_staging_policy(s=s, st=st, notes=cmd.notes)
            self._normalize_pending_for_required_tier(
                s,
                st,
                required_capacity_tier,
                cmd.notes,
            )
            lower_first_episode_continues = (
                str(policy_source_capacity_tier)
                == CapacityTier.ONE_LARGE.value
                and str(required_capacity_tier)
                == CapacityTier.LARGE_SMALL.value
                and st.staging_risk_load_kw is not None
                and float(st.staging_risk_load_kw)
                > self.tier_policy_cfg.one_large_capacity_kw
            )
            if (
                st.chwst_upstage_deferral_active
                and st.chwst_upstage_deferred_reason
                == "one_large_mild_overload_lower_first"
                and not lower_first_episode_continues
            ):
                st.chwst_upstage_deferral_active = False
                st.chwst_upstage_deferred_reason = ""
                st.chwst_upstage_deferred_target_c = None
                st.chwst_upstage_deferred_bucket = -1
                cmd.notes.append(
                    "ActionInterlock: terminate one_large lower-first episode "
                    "because overload intent cleared on an executed hourly decision"
                )
        completing_pending_stop = (
            bool(st.pending_chiller_stop)
            and not st.pending_chiller_start
            and st.last_chiller_target_n > 0
            and n_on_now > st.last_chiller_target_n
        )
        if completing_pending_stop:
            n_ch_target = st.last_chiller_target_n
            block_same_count_switch = False
            cmd.notes.append(
                "Gate: complete pending same-count switch stop before normal stage-down gating"
            )
        elif self.cfg.three_period_staging_enabled:
            n_ch_target = raw_n_ch_target
            block_same_count_switch = False
        else:
            n_ch_target, block_same_count_switch = self._apply_stage_anti_hunting(
                s=s,
                st=st,
                desired_n_target=raw_n_ch_target,
                n_on_now=n_on_now,
                notes=cmd.notes,
            )

        if (not self.cfg.allow_zero_chiller) and n_ch_target < 1:
            n_ch_target = 1

        st.last_chiller_target_n = n_ch_target
        cmd.notes.append(
            f"ChillerIntent: n_target={n_ch_target}, "
            f"util={intent.utilization:.3f}, "
            f"l_ref={intent.l_ref_kw:.1f}, "
            f"reason={intent.reason}"
        )

        # 2) allocate which units
        ch_prop = self.chiller_seq.allocate(
            s,
            st.chiller_state,
            n_ch_target,
            required_capacity_tier=required_capacity_tier,
            capacity_reference_kw=policy_capacity_reference_kw,
        )
        if block_same_count_switch and n_ch_target == n_on_now and (ch_prop.start or ch_prop.stop):
            cmd.notes.append(
                "Gate: keep current combo while anti-hunting hold is active"
            )
            ch_prop = type(ch_prop)(start=[], stop=[])

        if (
            n_ch_target != n_on_now
            and not ch_prop.start
            and not ch_prop.stop
        ):
            cmd.notes.append(
                "Gate: target stage count differs from actual, but no feasible "
                "start/stop was selected by allocator"
            )

        if (
            not self.cfg.three_period_staging_enabled
            and
            n_ch_target == n_on_now
            and (ch_prop.start or ch_prop.stop)
        ):
            cmd.notes.append(
                "ChillerSwitch: same-count combo switch "
                f"start={ch_prop.start}, stop={ch_prop.stop}"
            )

        if self._is_single_unit_same_capacity_switch(
            n_on_now=n_on_now,
            n_target=n_ch_target,
            start_units=ch_prop.start,
            stop_units=ch_prop.stop,
        ):
            cmd.notes.append(
                "Gate: blocked 1->1 same-capacity rotation to avoid "
                "temporary extra chiller at low-load/night operation"
            )
            ch_prop = type(ch_prop)(start=[], stop=[])

        if (
            n_ch_target == n_on_now
            and (ch_prop.start or ch_prop.stop)
            and self._capacity_tier_switch_blocked(
                s=s,
                st=st,
                start_units=ch_prop.start,
                stop_units=ch_prop.stop,
                notes=cmd.notes,
            )
        ):
            ch_prop = type(ch_prop)(start=[], stop=[])

        if not self.cfg.three_period_staging_enabled:
            ch_prop = self._apply_recommended_combo_hold(
                s=s,
                st=st,
                n_target=n_ch_target,
                proposal=ch_prop,
                notes=cmd.notes,
            )

        if (
            n_ch_target == n_on_now
            and st.pending_chiller_start
            and st.pending_chiller_stop
        ):
            cmd.notes.append(
                "Gate: pending same-count switch takes priority over new allocator switch"
            )
            ch_prop = type(ch_prop)(start=[], stop=[])

        if completing_pending_stop:
            pending_running_stops = [
                c for c in st.pending_chiller_stop
                if s.chiller_on.get(c, 0) == 1
            ]
            max_stops_needed = max(0, n_on_now - n_ch_target)
            pending_running_stops = pending_running_stops[:max_stops_needed]
            load_ref_for_pending_stop = max(
                float(intent.l_ref_kw or 0.0),
                float(s.load_kw or 0.0),
            )
            if (
                pending_running_stops
                and self._effective_capacity_after_stop(s, pending_running_stops)
                >= load_ref_for_pending_stop
            ):
                ch_prop = type(ch_prop)(start=[], stop=pending_running_stops)
                cmd.notes.append(
                    f"Gate: retry pending chiller_stop to finish switch {pending_running_stops}"
                )
            else:
                ch_prop = type(ch_prop)(start=[], stop=[])
                cmd.notes.append(
                    "Gate: hold pending chiller_stop because remaining capacity would be insufficient"
                )

        # stop can be executed immediately at top-of-hour
        cmd.chiller_stop = list(ch_prop.stop)
        if st.pending_chiller_stop:
            allowed_extra_stops = max(0, n_on_now - n_ch_target - len(cmd.chiller_stop))
            retry_stops: List[str] = []
            remaining_pending: List[str] = []
            for c in st.pending_chiller_stop:
                if c in cmd.chiller_stop:
                    continue
                if (
                    allowed_extra_stops > 0
                    and s.chiller_on.get(c, 0) == 1
                    and c not in cmd.chiller_stop
                ):
                    retry_stops.append(c)
                    allowed_extra_stops -= 1
                else:
                    remaining_pending.append(c)
            st.pending_chiller_stop = remaining_pending
            if retry_stops:
                cmd.chiller_stop.extend(retry_stops)
                cmd.notes.append("Gate: retry pending chiller_stop (top-of-hour)")

        # 3) handle start with optional interlock and pending retry
        start_candidates: List[str] = []

        if st.pending_chiller_start:
            start_candidates.extend(st.pending_chiller_start)
            st.pending_chiller_start.clear()
            cmd.notes.append("Gate: retry pending chiller_start (top-of-hour)")

        for c in ch_prop.start:
            if c not in start_candidates:
                start_candidates.append(c)

        pending_stop_for_switch = [
            c for c in st.pending_chiller_stop
            if s.chiller_on.get(c, 0) == 1 and c not in cmd.chiller_stop
        ]
        switch_stop_units = (
            list(cmd.chiller_stop)
            if cmd.chiller_stop
            else list(pending_stop_for_switch)
        )
        combo_hold_stop_units = list(switch_stop_units)
        same_count_switch = (
            n_ch_target == n_on_now
            and len(switch_stop_units) > 0
            and len(start_candidates) > 0
        )
        load_ref_for_stop_first = max(
            float(intent.l_ref_kw or 0.0),
            float(s.load_kw or 0.0),
        )
        stop_first_capacity_ok = (
            self._effective_capacity_after_stop(s, switch_stop_units)
            >= load_ref_for_stop_first
        )
        start_first_same_count_switch = (
            same_count_switch
            and (
                n_on_now - len(switch_stop_units) < 1
                or not stop_first_capacity_ok
            )
        )
        start_first_issued = False

        if start_first_same_count_switch:
            if (
                not stop_first_capacity_ok
                and self._is_same_capacity_combo_switch(
                    s=s,
                    start_units=start_candidates,
                    stop_units=switch_stop_units,
                )
                and not self._is_on_duty_same_capacity_rotation(
                    s=s,
                    st=st,
                    start_units=start_candidates,
                    stop_units=switch_stop_units,
                )
            ):
                cmd.notes.append(
                    "Gate: blocked same-capacity rotation because stop-first "
                    "capacity is insufficient"
                )
                cmd.chiller_stop = []
                start_candidates = []
                ch_prop.stop = []
                ch_prop.start = []
                same_count_switch = False
            elif not self._cooling_ready(s):
                cmd.notes.append(
                    "Gate: same-count switch requires start-first but cooling not ready"
                )
                cmd.chiller_stop = []
                start_candidates = []
                ch_prop.stop = []
                ch_prop.start = []
            else:
                cmd.chiller_start = list(start_candidates)
                st.pending_chiller_stop.extend(
                    [c for c in switch_stop_units if c not in st.pending_chiller_stop]
                )
                cmd.chiller_stop = []
                cmd.notes.append(
                    "Gate: same-count switch -> start first, stop deferred to next hour"
                )
                if not stop_first_capacity_ok:
                    cmd.notes.append(
                        "Gate: stop-first blocked because remaining capacity would be insufficient"
                    )
                start_first_issued = True
                start_candidates = []
                ch_prop.stop = []
                ch_prop.start = []
                same_count_switch = False

        if same_count_switch:
            if not cmd.chiller_stop:
                cmd.chiller_stop = list(switch_stop_units)
                st.pending_chiller_stop = [
                    c for c in st.pending_chiller_stop
                    if c not in set(cmd.chiller_stop)
                ]
                cmd.notes.append("Gate: retry pending chiller_stop for same-count switch")
            st.pending_chiller_start.extend(
                [c for c in start_candidates if c not in st.pending_chiller_start]
            )
            cmd.chiller_start = []
            cmd.notes.append("Gate: same-count switch -> stop first, defer chiller_start to next hour")
            start_candidates = []

        if start_first_issued:
            pass
        elif start_candidates and (not self._cooling_ready(s)):
            st.pending_chiller_start.extend(start_candidates)
            cmd.chiller_start = []
            cmd.notes.append("Gate: cooling not ready -> defer chiller_start to next hour")
        else:
            n_on_after_stop = n_on_now - len(cmd.chiller_stop)
            need = max(0, n_ch_target - n_on_after_stop)

            cmd.chiller_start = start_candidates[:need]

            leftover = start_candidates[need:]
            if leftover:
                st.pending_chiller_start.extend(leftover)
                cmd.notes.append("Gate: extra start candidates saved as pending")

        cmd.notes.append(
            f"ChillerCmd: start={cmd.chiller_start}, stop={cmd.chiller_stop}"
        )
        recommended_combo_units = self._target_units_from_proposal(
            s=s,
            start_units=cmd.chiller_start,
            stop_units=combo_hold_stop_units if start_first_issued else cmd.chiller_stop,
        )
        capacity_upstage_executed = False
        proposed_transition_action = bool(cmd.chiller_start or cmd.chiller_stop)
        if self.cfg.three_period_staging_enabled:
            capacity_upstage_executed = (
                proposed_transition_action
                and self._capacity_tier_weight(str(required_capacity_tier))
                > self._capacity_tier_weight(str(policy_source_capacity_tier))
            )
        previous_recommended_chws_sp_c = st.last_recommended_chws_sp_c
        st.pending_chwst_executable_hold_c = None
        self._apply_chws_sp_strategy(
            s=s,
            st=st,
            cmd=cmd,
            stage_change_considered=(
                raw_n_ch_target != n_on_now
                or is_stage_change_reason(intent.reason)
            ),
            load_utilization=intent.utilization,
            capacity_upstage_executed=capacity_upstage_executed,
        )
        arbitration_current_tier = str(
            policy_source_capacity_tier
            if policy_source_capacity_tier is not None
            else self._capacity_tier(self._current_units(s))
        )
        arbitration_target_tier = str(
            required_capacity_tier
            if required_capacity_tier is not None
            else self._capacity_tier(recommended_combo_units)
        )
        force_immediate_upstage = bool(
            arbitration_current_tier == CapacityTier.ONE_LARGE.value
            and arbitration_target_tier == CapacityTier.LARGE_SMALL.value
            and st.staging_reason in {
                "upshift_one_large_temperature_pressure",
                "upshift_mild_weather_immediate",
                "upshift_mild_weather_lower_unavailable",
            }
        )
        arbitration = self._arbitrate_chiller_and_chwst(
            s=s,
            st=st,
            cmd=cmd,
            current_tier=arbitration_current_tier,
            target_tier=arbitration_target_tier,
            previous_recommended_chws_sp_c=previous_recommended_chws_sp_c,
            force_immediate_upstage=force_immediate_upstage,
        )
        self._apply_one_large_capacity_pressure_relief(
            s=s,
            st=st,
            cmd=cmd,
            current_tier=arbitration_current_tier,
            target_tier=arbitration_target_tier,
        )
        self._apply_mild_weather_lower_first(s=s, st=st, cmd=cmd)
        if arbitration == "defer_upstage_for_chwst":
            st.last_chiller_target_n = int(staging_state_snapshot["last_chiller_target_n"])
            st.pending_chiller_start = list(staging_state_snapshot["pending_chiller_start"])
            st.pending_chiller_stop = list(staging_state_snapshot["pending_chiller_stop"])
            st.confirmed_capacity_tier = str(staging_state_snapshot["confirmed_capacity_tier"])
            st.confirmed_target_units = list(staging_state_snapshot["confirmed_target_units"])
            st.capacity_tier_change_ts = int(staging_state_snapshot["capacity_tier_change_ts"])
            st.last_recommended_combo_units = list(
                staging_state_snapshot["last_recommended_combo_units"]
            )
            st.last_recommended_combo_change_ts = int(
                staging_state_snapshot["last_recommended_combo_change_ts"]
            )

        final_transition_action = bool(cmd.chiller_start or cmd.chiller_stop)
        recommended_combo_units = self._target_units_from_proposal(
            s=s,
            start_units=cmd.chiller_start,
            stop_units=(
                combo_hold_stop_units
                if start_first_issued and arbitration != "defer_upstage_for_chwst"
                else cmd.chiller_stop
            ),
        )
        if self.cfg.three_period_staging_enabled:
            field_units = self._current_units(s)
            field_tier = self._policy_capacity_tier(field_units)
            if field_tier is not None:
                st.confirmed_capacity_tier = field_tier.value
                st.confirmed_target_units = sorted(field_units)
            if policy_transition_changed and not final_transition_action:
                cmd.notes.append(
                    "StagingPolicyCommit: transition deferred because no executable "
                    "chiller allocation remained after action arbitration"
                )
            elif policy_transition_changed:
                cmd.notes.append(
                    "StagingPolicyCommit: transition recommended; awaiting field confirmation"
                )
        self._update_recommended_combo_hold_state(
            s=s,
            st=st,
            recommended_units=recommended_combo_units,
        )
        self._record_capacity_downshift_raise_lock(
            s=s,
            st=st,
            cmd=cmd,
            target_units=recommended_combo_units,
        )

        # 4) bookkeeping
        self._accumulate_runtime(s, st, dt_s)

        if hasattr(self.chiller_seq, "update_trend_state"):
            self.chiller_seq.update_trend_state(s, st.chiller_state)

        return cmd
