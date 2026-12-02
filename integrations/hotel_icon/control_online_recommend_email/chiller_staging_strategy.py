from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
from zoneinfo import ZoneInfo


HK_TZ = ZoneInfo("Asia/Hong_Kong")


class CapacityTier(str, Enum):
    ONE_LARGE = "one_large"
    LARGE_SMALL = "large_small"
    TWO_LARGE = "two_large"


@dataclass(frozen=True)
class StagingPeriod:
    name: str
    start_hour: int
    end_hour: int


@dataclass(frozen=True)
class TierPolicyConfig:
    one_large_capacity_kw: float = 2200.0
    large_small_capacity_kw: float = 2800.0
    large_small_soft_capacity_kw: float = 3000.0
    tier_hold_s: int = 4 * 3600
    cool_mode_max_outdoor_c: float = 30.0
    cool_mode_chwr_threshold_c: float = 13.5
    cool_soft_capacity_chwr_threshold_c: float = 13.0
    hot_mode_chwr_threshold_c: float = 12.7
    hot_soft_capacity_chwr_threshold_c: float = 12.3
    hot_hard_capacity_risk_kw: float = 3200.0
    night_chwr_threshold_c: float = 13.5
    chwr_rapid_rise_delta_c: float = 0.4
    night_one_large_to_mixed_risk_kw: float = 2400.0
    night_one_large_chwr_threshold_c: float = 13.0
    night_one_large_rapid_rise_delta_c: float = 0.5
    morning_one_to_mixed_risk_kw: float = 2200.0
    morning_mixed_to_two_immediate_kw: float = 3000.0
    morning_mixed_to_two_conditional_kw: float = 2800.0
    peak_one_to_mixed_risk_kw: float = 2200.0
    peak_mixed_to_two_immediate_kw: float = 3000.0
    peak_mixed_to_two_conditional_kw: float = 2800.0
    peak_two_to_mixed_current_kw: float = 2600.0
    peak_two_to_mixed_forecast_kw: float = 2600.0
    peak_two_to_mixed_cool_current_kw: float = 2700.0
    peak_two_to_mixed_cool_forecast_kw: float = 2700.0
    peak_two_to_mixed_chwr_c: float = 12.5
    peak_two_to_mixed_confirmations: int = 3
    evening_one_to_mixed_risk_kw: float = 2200.0
    evening_mixed_to_two_conditional_kw: float = 2850.0
    evening_two_to_mixed_current_kw: float = 2700.0
    evening_two_to_mixed_forecast_kw: float = 2700.0
    evening_two_to_mixed_cool_current_kw: float = 2700.0
    evening_two_to_mixed_cool_forecast_kw: float = 2800.0
    evening_two_to_mixed_chwr_c: float = 12.5
    evening_two_to_mixed_confirmations: int = 2
    night_mixed_to_two_risk_kw: float = 3000.0
    night_two_to_mixed_current_kw: float = 2850.0
    night_two_to_mixed_cool_current_kw: float = 3000.0
    night_two_to_mixed_chwr_rise_max_c: float = 0.30
    night_two_to_mixed_cool_chwr_c: float = 13.0
    night_two_to_mixed_hot_chwr_c: float = 12.7
    night_mixed_to_one_current_kw: float = 2300.0
    night_mixed_to_one_forecast_kw: float = 2400.0
    mixed_to_one_current_kw: float = 2200.0
    mixed_to_one_forecast_kw: float = 2200.0
    mixed_to_one_chwr_c: float = 12.0
    mixed_to_one_confirmations: int = 2
    mild_weather_enter_c: float = 28.0
    mild_weather_exit_c: float = 29.0
    mild_one_large_lower_chwr_c: float = 12.5
    mild_one_large_immediate_chwr_c: float = 12.7
    mild_evening_mixed_to_one_forecast_kw: float = 2300.0


@dataclass(frozen=True)
class TierDecisionInput:
    ts: int
    current_tier: CapacityTier
    current_load_kw: float | None
    forecast_2h_peak_kw: float | None
    chwr_c: float | None
    chwr_delta_c: float | None
    chwr_quality: str = "good"
    current_combo_available: bool = True
    outdoor_temp_c: float | None = None
    outdoor_temp_2h_peak_c: float | None = None
    mild_weather_mode_active: bool = False
    field_chws_sp_c: float | None = None
    field_chws_sp_source: str = ""
    terminal_day_downshift_blocked: bool = False
    terminal_night_downshift_blocked: bool = False


@dataclass
class TierDecisionState:
    confirmed_tier: CapacityTier
    last_tier_change_ts: int = -1
    downshift_votes: int = 0
    period_name: str = ""


@dataclass(frozen=True)
class TierDecision:
    target_tier: CapacityTier
    period_name: str
    risk_load_kw: float | None
    downshift_votes: int
    changed: bool
    reason: str


def active_staging_period(ts: int) -> StagingPeriod:
    hour = datetime.fromtimestamp(int(ts), tz=HK_TZ).hour
    if 8 <= hour < 11:
        return StagingPeriod("morning", 8, 11)
    if 11 <= hour < 15:
        return StagingPeriod("peak", 11, 15)
    if 15 <= hour < 18:
        return StagingPeriod("evening", 15, 18)
    return StagingPeriod("night", 18, 8)


def next_mild_weather_mode(
    previous_active: bool,
    outdoor_temp_c: float | None,
    outdoor_2h_peak_c: float | None,
    cfg: TierPolicyConfig | None = None,
) -> bool:
    """Apply the configured weather hysteresis; unknown weather uses base rules."""
    cfg = cfg or TierPolicyConfig()
    if outdoor_temp_c is None or outdoor_2h_peak_c is None:
        return False
    current = float(outdoor_temp_c)
    peak = float(outdoor_2h_peak_c)
    if not math.isfinite(current) or not math.isfinite(peak):
        return False
    if current > cfg.mild_weather_exit_c or peak > cfg.mild_weather_exit_c:
        return False
    if current <= cfg.mild_weather_enter_c and peak <= cfg.mild_weather_enter_c:
        return True
    return bool(previous_active)


def _risk_load(current_load_kw: float | None, forecast_peak_kw: float | None) -> float | None:
    if current_load_kw is None:
        return float(forecast_peak_kw) if forecast_peak_kw is not None else None
    if forecast_peak_kw is None:
        return float(current_load_kw)
    return 0.6 * float(current_load_kw) + 0.4 * float(forecast_peak_kw)


def _one_large_capacity_risk_kw(
    current_load_kw: float | None,
    forecast_peak_kw: float | None,
) -> float | None:
    valid = [
        float(value)
        for value in (current_load_kw, forecast_peak_kw)
        if value is not None
    ]
    return max(valid) if valid else None


def _result(
    tier: CapacityTier,
    current: CapacityTier,
    period: StagingPeriod,
    risk_load_kw: float | None,
    votes: int,
    reason: str,
) -> TierDecision:
    return TierDecision(
        target_tier=tier,
        period_name=period.name,
        risk_load_kw=risk_load_kw,
        downshift_votes=votes,
        changed=tier != current,
        reason=reason,
    )


def staging_temperature_pressure(
    data: TierDecisionInput,
    cfg: TierPolicyConfig,
) -> tuple[str, float, bool, bool]:
    """Return weather mode, active CHWR threshold, rapid-rise and pressure flags."""
    cool_mode = (
        data.outdoor_temp_c is not None
        and data.outdoor_temp_2h_peak_c is not None
        and float(data.outdoor_temp_c) < cfg.cool_mode_max_outdoor_c
        and float(data.outdoor_temp_2h_peak_c) < cfg.cool_mode_max_outdoor_c
    )
    mode = "cool" if cool_mode else "hot"
    threshold = (
        cfg.cool_mode_chwr_threshold_c
        if cool_mode
        else cfg.hot_mode_chwr_threshold_c
    )
    rapid_rise = (
        data.chwr_delta_c is not None
        and float(data.chwr_delta_c) > cfg.chwr_rapid_rise_delta_c
    )
    threshold_reached = (
        data.chwr_c is not None
        and float(data.chwr_c) >= threshold
    )
    return mode, threshold, rapid_rise, bool(threshold_reached or rapid_rise)


def decide_capacity_tier(
    data: TierDecisionInput,
    state: TierDecisionState,
    cfg: TierPolicyConfig,
) -> TierDecision:
    period = active_staging_period(data.ts)
    current = state.confirmed_tier
    risk_load_kw = (
        _one_large_capacity_risk_kw(
            data.current_load_kw,
            data.forecast_2h_peak_kw,
        )
        if current == CapacityTier.ONE_LARGE and period.name != "night"
        else _risk_load(data.current_load_kw, data.forecast_2h_peak_kw)
    )
    chwr = float(data.chwr_c) if data.chwr_c is not None else None
    weather_mode, _, rapid_rise, temperature_pressure = staging_temperature_pressure(
        data, cfg
    )
    cool_soft_capacity_chwr_pressure = (
        chwr is not None and chwr > cfg.cool_soft_capacity_chwr_threshold_c
    )
    cool_soft_capacity_pressure = rapid_rise or cool_soft_capacity_chwr_pressure
    night_temperature_pressure = rapid_rise or (
        chwr is not None and chwr >= cfg.night_chwr_threshold_c
    )
    votes_before_decision = (
        0
        if state.period_name and state.period_name != period.name
        else int(state.downshift_votes)
    )

    if risk_load_kw is not None:
        soft_capacity_exceeded = (
            current == CapacityTier.LARGE_SMALL
            and period.name != "night"
            and risk_load_kw > cfg.large_small_soft_capacity_kw
        )
        hot_direct_chwr_upstage = (
            current == CapacityTier.LARGE_SMALL
            and period.name != "night"
            and weather_mode == "hot"
            and chwr is not None
            and chwr >= cfg.hot_mode_chwr_threshold_c
        )
        hot_early_warning_upstage = (
            current == CapacityTier.LARGE_SMALL
            and period.name != "night"
            and weather_mode == "hot"
            and risk_load_kw > cfg.large_small_soft_capacity_kw
            and chwr is not None
            and chwr > cfg.hot_soft_capacity_chwr_threshold_c
            and rapid_rise
        )
        if hot_direct_chwr_upstage:
            return _result(
                CapacityTier.TWO_LARGE,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_hot_direct_chwr",
            )
        if hot_early_warning_upstage:
            return _result(
                CapacityTier.TWO_LARGE,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_hot_early_warning",
            )
        if current == CapacityTier.LARGE_SMALL and period.name != "night" and weather_mode == "hot":
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                "hold_hot_large_small",
            )
        if soft_capacity_exceeded and cool_soft_capacity_pressure:
            return _result(
                CapacityTier.TWO_LARGE,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_cool_soft_capacity_chwr"
                if cool_soft_capacity_chwr_pressure
                else "upshift_cool_soft_capacity_rapid_rise",
            )
        if soft_capacity_exceeded:
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                "hold_cool_soft_capacity_water_pressure_required",
            )

    if current == CapacityTier.ONE_LARGE:
        if data.mild_weather_mode_active and period.name != "night":
            if risk_load_kw is not None and risk_load_kw > cfg.one_large_capacity_kw:
                if data.chwr_quality == "good" and chwr is not None:
                    immediate = (
                        rapid_rise
                        or chwr > cfg.mild_one_large_immediate_chwr_c
                    )
                    if immediate:
                        return _result(
                            CapacityTier.LARGE_SMALL, current, period,
                            risk_load_kw, 0, "upshift_mild_weather_immediate",
                        )
                    if chwr > cfg.mild_one_large_lower_chwr_c:
                        reliable_sp = (
                            data.field_chws_sp_c is not None
                            and data.field_chws_sp_source
                            in {"configured_point", "manual_current_config"}
                        )
                        if not reliable_sp or float(data.field_chws_sp_c) <= 7.0:
                            return _result(
                                CapacityTier.LARGE_SMALL, current, period,
                                risk_load_kw, 0,
                                "upshift_mild_weather_lower_unavailable",
                            )
                        return _result(
                            current, current, period, risk_load_kw, 0,
                            "hold_mild_weather_lower_chwst_first",
                        )
            return _result(
                current, current, period, risk_load_kw, 0,
                "hold_mild_weather_one_large",
            )
        one_large_night_temperature_pressure = (
            (chwr is not None and chwr >= cfg.night_one_large_chwr_threshold_c)
            or (
                data.chwr_delta_c is not None
                and float(data.chwr_delta_c) > cfg.night_one_large_rapid_rise_delta_c
            )
        )
        active_temperature_pressure = (
            data.chwr_quality == "good"
            and (
                one_large_night_temperature_pressure
                if period.name == "night"
                else temperature_pressure
            )
        )
        capacity_pressure = (
            risk_load_kw is not None
            and (
                risk_load_kw >= cfg.night_one_large_to_mixed_risk_kw
                if period.name == "night"
                else risk_load_kw > cfg.one_large_capacity_kw
            )
        )
        if capacity_pressure and active_temperature_pressure:
            return _result(
                CapacityTier.LARGE_SMALL,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_one_large_temperature_pressure",
            )
        if capacity_pressure:
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                "hold_one_large_capacity_waiting_temperature_pressure",
            )

    if current == CapacityTier.LARGE_SMALL and period.name == "night":
        if (
            risk_load_kw is not None
            and risk_load_kw >= cfg.night_mixed_to_two_risk_kw
            and night_temperature_pressure
        ):
            return _result(
                CapacityTier.TWO_LARGE,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_large_small_night_load_and_chwr",
            )

    if current == CapacityTier.LARGE_SMALL and period.name != "night":
        if period.name == "morning":
            conditional_load = cfg.morning_mixed_to_two_conditional_kw
        elif period.name == "peak":
            conditional_load = cfg.peak_mixed_to_two_conditional_kw
        else:
            conditional_load = cfg.evening_mixed_to_two_conditional_kw
        if (
            risk_load_kw is not None
            and risk_load_kw >= conditional_load
            and temperature_pressure
        ):
            return _result(
                CapacityTier.TWO_LARGE,
                current,
                period,
                risk_load_kw,
                0,
                "upshift_large_small_period_threshold",
            )

    in_hold = (
        state.last_tier_change_ts >= 0
        and int(data.ts) - int(state.last_tier_change_ts) < cfg.tier_hold_s
    )
    if in_hold:
        return _result(
            current,
            current,
            period,
            risk_load_kw,
            0,
            "hold_tier_minimum_4h",
        )

    if data.chwr_quality != "good":
        return _result(
            current,
            current,
            period,
            risk_load_kw,
            0,
            "hold_degraded_chwr_blocks_downshift",
        )

    if current == CapacityTier.TWO_LARGE and (
        data.terminal_night_downshift_blocked
        if period.name == "night" else data.terminal_day_downshift_blocked
    ):
        return _result(
            current, current, period, risk_load_kw, 0,
            "hold_terminal_temperature_near_upper_limit",
        )

    if current == CapacityTier.TWO_LARGE and period.name == "night":
        night_downshift_data_complete = (
            data.current_load_kw is not None
            and chwr is not None
            and data.chwr_delta_c is not None
        )
        if not night_downshift_data_complete:
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                "hold_missing_downshift_input",
            )
        current_load = float(data.current_load_kw)
        if weather_mode == "cool":
            qualifies = (
                current_load < cfg.night_two_to_mixed_cool_current_kw
                and chwr < cfg.night_two_to_mixed_cool_chwr_c
                and float(data.chwr_delta_c)
                <= cfg.night_two_to_mixed_chwr_rise_max_c
            )
        else:
            qualifies = (
                current_load <= cfg.night_two_to_mixed_current_kw
                and chwr < cfg.night_two_to_mixed_hot_chwr_c
                and float(data.chwr_delta_c)
                <= cfg.night_two_to_mixed_chwr_rise_max_c
            )
        if qualifies:
            return _result(
                CapacityTier.LARGE_SMALL,
                current,
                period,
                risk_load_kw,
                0,
                "downshift_two_large_night_immediate",
            )
        return _result(
            current,
            current,
            period,
            risk_load_kw,
            0,
            "hold_current_tier",
        )

    complete_downshift_data = (
        data.current_load_kw is not None
        and data.forecast_2h_peak_kw is not None
        and chwr is not None
        and (
            data.chwr_delta_c is not None
            or (current == CapacityTier.LARGE_SMALL and period.name == "night")
        )
    )
    if not complete_downshift_data:
        return _result(
            current,
            current,
            period,
            risk_load_kw,
            0,
            "hold_missing_downshift_input",
        )

    current_load = float(data.current_load_kw)
    forecast_peak = float(data.forecast_2h_peak_kw)
    chwr_not_rising = (
        data.chwr_delta_c is not None
        and float(data.chwr_delta_c) <= 0.0
    )

    if current == CapacityTier.TWO_LARGE:
        if period.name == "morning":
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                "hold_morning_two_large",
            )
        if period.name == "peak":
            current_limit = (
                cfg.peak_two_to_mixed_cool_current_kw
                if weather_mode == "cool"
                else cfg.peak_two_to_mixed_current_kw
            )
            forecast_limit = (
                cfg.peak_two_to_mixed_cool_forecast_kw
                if weather_mode == "cool"
                else cfg.peak_two_to_mixed_forecast_kw
            )
            qualifies = (
                current_load <= current_limit
                and forecast_peak <= forecast_limit
                and chwr < cfg.peak_two_to_mixed_chwr_c
                and chwr_not_rising
            )
            required = cfg.peak_two_to_mixed_confirmations
        else:
            current_limit = (
                cfg.evening_two_to_mixed_cool_current_kw
                if weather_mode == "cool"
                else cfg.evening_two_to_mixed_current_kw
            )
            forecast_limit = (
                cfg.evening_two_to_mixed_cool_forecast_kw
                if weather_mode == "cool"
                else cfg.evening_two_to_mixed_forecast_kw
            )
            qualifies = (
                current_load <= current_limit
                and forecast_peak <= forecast_limit
                and chwr < cfg.evening_two_to_mixed_chwr_c
                and chwr_not_rising
            )
            required = cfg.evening_two_to_mixed_confirmations
        if qualifies:
            votes = votes_before_decision + 1
            if votes >= required:
                return _result(
                    CapacityTier.LARGE_SMALL,
                    current,
                    period,
                    risk_load_kw,
                    0,
                    "downshift_two_large_confirmed",
                )
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                votes,
                f"downshift_confirm_{votes}_of_{required}",
            )

    if current == CapacityTier.LARGE_SMALL:
        if period.name in {"morning", "peak"}:
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                0,
                f"hold_{period.name}_large_small",
            )
        mixed_to_one_current_kw = (
            cfg.night_mixed_to_one_current_kw
            if period.name == "night"
            else cfg.mixed_to_one_current_kw
        )
        mixed_to_one_forecast_kw = (
            cfg.night_mixed_to_one_forecast_kw
            if period.name == "night"
            else (
                cfg.mild_evening_mixed_to_one_forecast_kw
                if period.name == "evening" and data.mild_weather_mode_active
                else cfg.mixed_to_one_forecast_kw
            )
        )
        qualifies = (
            current_load <= mixed_to_one_current_kw
            and forecast_peak <= mixed_to_one_forecast_kw
            and (
                period.name == "night"
                or chwr < cfg.mixed_to_one_chwr_c
            )
            and (period.name == "night" or chwr_not_rising)
        )
        comfort_blocks_downshift = (
            data.terminal_night_downshift_blocked
            if period.name == "night"
            else data.terminal_day_downshift_blocked
        )
        if qualifies and comfort_blocks_downshift:
            return _result(
                current, current, period, risk_load_kw, 0,
                "hold_terminal_temperature_near_upper_limit",
            )
        if qualifies:
            votes = votes_before_decision + 1
            required = 1 if period.name == "night" else cfg.mixed_to_one_confirmations
            if votes >= required:
                return _result(
                    CapacityTier.ONE_LARGE,
                    current,
                    period,
                    risk_load_kw,
                    0,
                    "downshift_large_small_confirmed",
                )
            return _result(
                current,
                current,
                period,
                risk_load_kw,
                votes,
                f"downshift_confirm_{votes}_of_{required}",
            )

    reason = "hold_current_tier"
    if not data.current_combo_available:
        reason = "hold_tier_replace_unavailable_unit"
    return _result(current, current, period, risk_load_kw, 0, reason)
