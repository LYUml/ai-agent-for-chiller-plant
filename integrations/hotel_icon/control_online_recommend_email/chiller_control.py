from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from core.types import Sensors
from display_units import PERMANENTLY_HIDDEN_ACTUAL_UNITS
from modules.chiller_sequencer import (
    ChillerSequencer,
    ChillerSequencerConfig,
    ChillerState,
)
from supervisor import Supervisor, SupervisorConfig, SupervisorState

CHILLERS = ["WCC1", "WCC2", "WCC3", "WCC4"]
PERMANENTLY_DISABLED_CHILLERS = sorted(PERMANENTLY_HIDDEN_ACTUAL_UNITS)
TOWERS = ["CT1", "CT2", "CT3", "CT4"]
CAPACITY_KW = {
    "WCC1": 2462.0,
    "WCC2": 2462.0,
    "WCC3": 2462.0,
    "WCC4": 1055.0,
}
LAG_HISTORY = 24
FORECAST_DT_S = 15 * 60


def add_load_lags(
    df: pd.DataFrame,
    history: int = LAG_HISTORY,
    load_col: str = "load_kw",
    lag_dt_s: int = FORECAST_DT_S,
) -> pd.DataFrame:
    df = df.copy()
    df[load_col] = pd.to_numeric(df[load_col], errors="coerce")

    if "datetime_utc" in df.columns:
        lag_time = pd.to_datetime(df["datetime_utc"], utc=True, errors="coerce")
    elif "ts" in df.columns:
        lag_time = pd.to_datetime(df["ts"], unit="s", utc=True, errors="coerce")
    else:
        lag_time = None

    if lag_time is not None and lag_time.notna().any():
        ordered = df.copy()
        ordered["_lag_time"] = lag_time
        ordered["_orig_pos"] = range(len(ordered))
        ordered = ordered.sort_values("_lag_time").copy()

        valid = ordered["_lag_time"].notna()
        base = pd.Series(
            ordered.loc[valid, load_col].to_numpy(dtype=float),
            index=pd.DatetimeIndex(ordered.loc[valid, "_lag_time"]),
        ).sort_index()
        base = base[~base.index.duplicated(keep="last")]

        if not base.empty:
            base = base.dropna()

        if not base.empty:
            for k in range(1, history + 1):
                lagged = pd.Series(index=ordered.index, dtype=float)
                target_times = pd.DatetimeIndex(ordered.loc[valid, "_lag_time"]) - pd.Timedelta(
                    seconds=int(lag_dt_s) * k
                )
                lookup_index = base.index.union(target_times).sort_values()
                lookup = base.reindex(lookup_index).interpolate(method="time")
                lagged.loc[valid] = lookup.reindex(target_times).to_numpy(dtype=float)
                ordered[f"load_lag_{k}"] = lagged

            ordered = ordered.sort_values("_orig_pos").drop(columns=["_lag_time", "_orig_pos"])
            ordered.index = df.index
            return ordered

    for k in range(1, history + 1):
        df[f"load_lag_{k}"] = df[load_col].shift(k)
    return df


def pick_num(row: pd.Series | Dict[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        value = row.get(key, None)
        if value is None:
            continue
        if pd.isna(value):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def pick_str(row: pd.Series | Dict[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = row.get(key, None)
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except Exception:
            pass
        text = str(value).strip()
        if text:
            return text
    return None


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default

    if isinstance(value, bool):
        return int(value)

    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "on", "yes", "active", "enabled", "running"}:
            return 1
        if text in {"false", "off", "no", "inactive", "disabled", "stopped"}:
            return 0

    try:
        if pd.isna(value):
            return default
    except Exception:
        pass

    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def pick_int(
    row: pd.Series | Dict[str, Any],
    *keys: str,
    default: int = 0,
) -> int:
    for key in keys:
        if key not in row:
            continue
        value = row.get(key, None)
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except Exception:
            pass
        return _coerce_int(value, default=default)
    return default


def build_controller(dt_s: int = FORECAST_DT_S) -> Tuple[Supervisor, SupervisorState, int]:
    ch_cfg = ChillerSequencerConfig(
        chillers=CHILLERS,
        cap_kw=CAPACITY_KW,
        permanently_disabled_chillers=PERMANENTLY_DISABLED_CHILLERS,
        min_on_s=30 * 60,
        min_off_s=30 * 60,
        up_th=0.95,
        down_th=0.55,
        stage_down_max_chwr_c=12.0,
        stage_up_direct_util=1.0,
        stage_up_direct_kw_deadband=100.0,
        comfort_chwr_c=13.5,
        stage_up_min_chws_sp_c=7.0,
        comfort_stage_up_observe_s=3600,
        min_on_units=1,
        max_on_units=2,
        reserve_kw=700.0,
        large_unit_capacity_threshold_kw=2000.0,
        single_large_effective_capacity_kw=2200.0,
        large_small_effective_capacity_kw=2800.0,
        stage_down_margin_ratio=0.85,
        long_forecast_horizon_s=2 * 3600,
        night_stage_down_enabled=False,
        night_stage_down_start_hour=18,
        night_stage_down_end_hour=8,
        night_stage_down_max_chwr_c=14.0,
        night_stage_down_max_chwr_slope_c_per_h=0.30,
        night_stage_down_max_load_kw=2400.0,
        morning_stage_up_enabled=True,
        morning_stage_up_start_hour=6,
        morning_stage_up_end_hour=10,
        default_pred_dt_s=FORECAST_DT_S,
        startup_s=20 * 60,
        buffer_s=10 * 60,
        plan_horizon_s=60 * 60,
        persist_m=2,
        # Use a 60-minute persistence window for staging decisions.
        # l_ref is the smaller value among the top-2 predicted loads in this window.
        persist_window_s=60 * 60,
        valve_hi=0.95,
        chwr_slope_up_c_per_s=0.0002,
        chwr_slope_down_c_per_s=-0.0002,
        require_tight_for_stage_up=True,
        block_stage_down_when_chwr_rising=True,
        chwr_slope_block_stage_down_c_per_s=0.0002,
        plr_min=0.25,
        plr_max=0.95,
        best_plr=0.75,
        start_penalty=10.0,
        stop_penalty=2.0,
        w_decay=0.9,
        same_capacity_rotation_enabled=True,
        same_capacity_rotation_min_gap_s=400 * 3600,
        same_capacity_rotation_bonus=4.0,
        same_capacity_rotation_start_penalty=2.0,
        same_capacity_rotation_stop_penalty=1.0,
        same_capacity_rotation_runtime_weight=1.0 / 3600.0,
        weekly_lead_rotation_enabled=True,
        weekly_lead_chillers=["WCC1", "WCC2", "WCC3"],
        weekly_lead_timezone="Asia/Hong_Kong",
        # Allow same-count combo switching so the optimizer can swap
        # between large/small chillers without forcing a stage change.
        keep_current_when_stage_count_unchanged=False,
    )

    sup_cfg = SupervisorConfig(
        hour_s=3600,
        allow_zero_chiller=False,
        require_tower_before_chiller=False,
        require_cwp_before_chiller=False,
        stage_up_confirm_hours=1,
        stage_down_confirm_hours=2,
        stage_change_lock_s=2 * 3600,
        chws_sp_step_c=0.5,
        chws_sp_raise_large_step_c=0.5,
        chws_sp_raise_large_chwr_max_c=12.0,
        chws_sp_raise_chwr_max_c=13.0,
        chws_sp_lower_chwr_over_c=13.0,
        chws_sp_lower_chwr_min_c=13.5,
        chws_sp_immediate_lower_chwr_c=14.0,
        chws_sp_raise_confirm_hours=1,
        chws_sp_lower_confirm_hours=2,
        chws_sp_change_lock_s=0,
        chws_sp_min_c=7.0,
        chws_sp_max_c=9.0,
        chws_sp_raise_util_max=0.80,
        chws_sp_raise_future_chwr_limit_c=13.5,
        chws_sp_raise_high_util_bypass_chwr_max_c=12.0,
        chws_sp_raise_high_util_bypass_future_chwr_limit_c=13.0,
        record_recommended_chws_sp_change=False,
        chwst_window_strategy_enabled=True,
        chwst_window_estimated_chwr_limit_c=13.0,
        chwst_window_actual_load_exceed_ratio=1.10,
        chwst_window_cool_mode_max_outdoor_c=30.0,
        chwst_window_cool_chwr_threshold_c=13.5,
        chwst_window_hot_chwr_threshold_c=12.8,
        chwst_daytime_hot_raise_estimated_chwr_max_c=12.2,
        chwst_night_raise_chwr_max_c=12.0,
        chwst_night_hot_chwr_threshold_c=13.0,
        chwst_min_dwell_s=2 * 3600,
        chwst_transition_confirmations=2,
        chwst_night_hot_lower_chwr_c=13.0,
        chwst_night_cool_lower_chwr_c=13.5,
        chwst_night_rapid_rise_c=0.35,
        capacity_tier_hysteresis_enabled=True,
        mixed_to_large_load_kw=2800.0,
        mixed_to_large_min_chwr_c=13.0,
        mixed_to_large_chwr_c=13.5,
        large_to_mixed_load_kw=2800.0,
        large_to_mixed_chwr_c=12.0,
        large_to_mixed_confirm_hours=2,
        recommended_combo_min_hold_s=2 * 3600,
        recommended_combo_break_chwr_c=13.5,
        three_period_staging_enabled=True,
        mild_weather_overlay_enabled=True,
    )

    chiller_seq = ChillerSequencer(ch_cfg)
    sup = Supervisor(cfg=sup_cfg, chiller_seq=chiller_seq)
    st = SupervisorState(chiller_state=ChillerState())
    return sup, st, dt_s


def load_forecaster_safe(model_path: str) -> Tuple[Optional[Any], Optional[str]]:
    try:
        from models.load_forecaster import XGB1h4ptsLoadForecaster

        return XGB1h4ptsLoadForecaster(model_path), None
    except Exception as exc:
        return None, str(exc)


def _prediction_from_existing_columns(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    candidate_sets = [
        ["load_pred_0", "load_pred_15", "load_pred_30", "load_pred_45"],
        ["load_pred_kw", "load_pred_15", "load_pred_30", "load_pred_45"],
        ["pred_t15", "pred_t30", "pred_t45", "pred_t60"],
    ]

    for cols in candidate_sets:
        seq: List[float] = []
        for col in cols:
            value = pick_num(row, col)
            if value is None:
                break
            seq.append(float(value))
        if len(seq) == 4:
            return {
                "load_pred_kw": seq[0],
                "load_pred_seq_kw": seq,
                "load_pred_dt_s": FORECAST_DT_S,
                "prediction_source": f"row_columns[{','.join(cols)}]",
            }
    return None


def build_prediction(row: Dict[str, Any], forecaster: Optional[Any]) -> Dict[str, Any]:
    if forecaster is not None:
        try:
            prediction = forecaster.predict_from_row(row)
            prediction["prediction_source"] = "xgboost_model"
            return prediction
        except Exception:
            pass

    from_columns = _prediction_from_existing_columns(row)
    if from_columns is not None:
        return from_columns

    load_now = pick_num(row, "load_kw")
    load_now = 0.0 if load_now is None else float(load_now)
    seq = [load_now] * 4
    return {
        "load_pred_kw": seq[0],
        "load_pred_seq_kw": seq,
        "load_pred_dt_s": FORECAST_DT_S,
        "prediction_source": "persistence_fallback",
    }


def row_to_sensors(
    row: pd.Series,
    forecaster: Optional[Any] = None,
) -> Tuple[Sensors, str]:
    prediction = build_prediction(row.to_dict(), forecaster)

    chws_c = pick_num(row, "chws_c", "chw_supply_c")
    chwr_c = pick_num(row, "chwr_c", "chw_return_c")
    chwr_quality = pick_str(
        row,
        "chwr_control_quality",
        "calculated_chwr_quality",
        "chwr_quality",
    ) or "good"
    future_outdoor_temps = [
        value
        for minutes in range(15, 121, 15)
        if (value := pick_num(row, f"temp_t+{minutes}")) is not None
    ]

    sensors = Sensors(
        ts=int(float(row["ts"])),
        load_kw=float(
            pick_num(row, "load_kw")
            if pick_num(row, "load_kw") is not None
            else prediction["load_pred_kw"]
        ),
        load_pred_kw=prediction["load_pred_kw"],
        load_pred_seq_kw=prediction["load_pred_seq_kw"],
        load_pred_dt_s=prediction["load_pred_dt_s"],
        wbt_c=pick_num(row, "wbt_c", "temp", "wet_bulb_c"),
        outdoor_temp_c=pick_num(row, "temp"),
        outdoor_temp_2h_peak_c=(
            max(future_outdoor_temps) if future_outdoor_temps else None
        ),
        cws_supply_c=pick_num(row, "cws_supply_c"),
        cws_return_c=pick_num(row, "cws_return_c"),
        chws_c=chws_c,
        chwr_c=chwr_c,
        chwr_quality=chwr_quality,
        field_chws_sp_c=pick_num(row, "field_chws_sp_c", "chws_sp_field_c", "chws_sp_c"),
        field_chws_sp_source=pick_str(row, "field_chws_sp_source"),
        dp_chw_kpa=pick_num(row, "dp_chw_kpa"),
        terminal_valve_max=pick_num(row, "valve_max", "terminal_valve_max"),
        chiller_on={
            c: (
                0
                if c in PERMANENTLY_DISABLED_CHILLERS
                else pick_int(row, f"{c}_on", default=0)
            )
            for c in CHILLERS
        },
        chiller_fault={c: pick_int(row, f"{c}_fault", default=0) for c in CHILLERS},
        chiller_available={
            c: (
                0
                if c in PERMANENTLY_DISABLED_CHILLERS
                else pick_int(row, f"{c}_available", f"{c}_auto", default=1)
            )
            for c in CHILLERS
        },
        tower_on={t: pick_int(row, f"{t}_on", default=0) for t in TOWERS},
        tower_fault={t: pick_int(row, f"{t}_fault", default=0) for t in TOWERS},
        pump_on={
            "CHWP": pick_int(row, "CHWP_on", default=1),
            "CWP": pick_int(row, "CWP_on", default=1),
        },
        pump_fault={
            "CHWP": pick_int(row, "CHWP_fault", default=0),
            "CWP": pick_int(row, "CWP_fault", default=0),
        },
    )
    return sensors, prediction["prediction_source"]


def hydrate_state_from_history(
    state: SupervisorState,
    history_df: pd.DataFrame,
) -> SupervisorState:
    if history_df.empty:
        return state

    df = history_df.sort_values("ts").reset_index(drop=True).copy()
    ts_list = [int(float(ts)) for ts in df["ts"].tolist()]
    current = df.iloc[-1]
    previous = df.iloc[-2] if len(df) >= 2 else current

    for chiller in CHILLERS:
        col = f"{chiller}_on"
        if chiller in PERMANENTLY_DISABLED_CHILLERS or col not in df.columns:
            series = pd.Series([0] * len(df))
        else:
            series = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)

        state.prev_chiller_on[chiller] = int(series.iloc[-1])

        rising_ts = [
            ts_list[i]
            for i in range(1, len(series))
            if int(series.iloc[i - 1]) == 0 and int(series.iloc[i]) == 1
        ]
        falling_ts = [
            ts_list[i]
            for i in range(1, len(series))
            if int(series.iloc[i - 1]) == 1 and int(series.iloc[i]) == 0
        ]

        if rising_ts:
            state.chiller_state.last_on_ts[chiller] = rising_ts[-1]
        elif (series == 1).any():
            first_on_idx = int(series[series == 1].index[0])
            state.chiller_state.last_on_ts[chiller] = ts_list[first_on_idx]

        if falling_ts:
            state.chiller_state.last_off_ts[chiller] = falling_ts[-1]
        elif (series == 0).any():
            first_off_idx = int(series[series == 0].index[0])
            state.chiller_state.last_off_ts[chiller] = ts_list[first_off_idx]

        runtime_s = 0
        for i in range(1, len(series)):
            if int(series.iloc[i - 1]) == 1:
                runtime_s += max(0, ts_list[i] - ts_list[i - 1])
        state.chiller_state.runtime_s[chiller] = runtime_s

    if "chwr_c" in previous or "chw_return_c" in previous:
        prev_chwr = pick_num(previous, "chwr_c", "chw_return_c")
        if prev_chwr is not None:
            state.chiller_state.last_chwr_c = prev_chwr
            state.chiller_state.last_ts = int(float(previous["ts"]))

    if state.last_hour_bucket < 0:
        state.last_hour_bucket = -1

    state.last_chiller_target_n = sum(state.prev_chiller_on.values())
    return state


def supervisor_state_to_dict(state: SupervisorState) -> Dict[str, Any]:
    payload = asdict(state)
    payload["version"] = 1
    return payload


def supervisor_state_from_dict(payload: Dict[str, Any]) -> SupervisorState:
    chiller_state_payload = payload.get("chiller_state", {}) or {}
    chiller_state = ChillerState(
        runtime_s=chiller_state_payload.get("runtime_s", {}) or {},
        last_on_ts=chiller_state_payload.get("last_on_ts", {}) or {},
        last_off_ts=chiller_state_payload.get("last_off_ts", {}) or {},
        lead_chiller=chiller_state_payload.get("lead_chiller"),
        last_chwr_c=chiller_state_payload.get("last_chwr_c"),
        last_ts=chiller_state_payload.get("last_ts"),
        last_chwr_quality=str(
            chiller_state_payload.get("last_chwr_quality", "unavailable")
            or "unavailable"
        ),
    )
    return SupervisorState(
        chiller_state=chiller_state,
        last_hour_bucket=int(payload.get("last_hour_bucket", -1)),
        last_chiller_target_n=int(payload.get("last_chiller_target_n", 0)),
        stage_up_votes=int(payload.get("stage_up_votes", 0)),
        stage_down_votes=int(payload.get("stage_down_votes", 0)),
        last_stage_change_ts=int(payload.get("last_stage_change_ts", -1)),
        last_stage_change_dir=int(payload.get("last_stage_change_dir", 0)),
        chws_sp_c=payload.get("chws_sp_c"),
        last_field_chws_sp_c=payload.get("last_field_chws_sp_c"),
        last_recommended_chws_sp_c=payload.get("last_recommended_chws_sp_c"),
        last_chws_sp_change_ts=int(payload.get("last_chws_sp_change_ts", -1)),
        last_chws_sp_change_source=str(payload.get("last_chws_sp_change_source", "")),
        chws_sp_raise_votes=int(payload.get("chws_sp_raise_votes", 0)),
        chws_sp_lower_votes=int(payload.get("chws_sp_lower_votes", 0)),
        chws_sp_chwr_rise_votes=int(payload.get("chws_sp_chwr_rise_votes", 0)),
        last_capacity_downshift_ts=int(payload.get("last_capacity_downshift_ts", -1)),
        large_to_mixed_votes=int(payload.get("large_to_mixed_votes", 0)),
        last_recommended_combo_units=list(payload.get("last_recommended_combo_units", []) or []),
        last_recommended_combo_change_ts=int(payload.get("last_recommended_combo_change_ts", -1)),
        last_advisory_combo_units=list(payload.get("last_advisory_combo_units", []) or []),
        last_advisory_combo_change_ts=int(payload.get("last_advisory_combo_change_ts", -1)),
        confirmed_capacity_tier=str(payload.get("confirmed_capacity_tier", "")),
        capacity_tier_change_ts=int(payload.get("capacity_tier_change_ts", -1)),
        capacity_tier_downshift_votes=int(payload.get("capacity_tier_downshift_votes", 0)),
        staging_period_name=str(payload.get("staging_period_name", "")),
        staging_risk_load_kw=payload.get("staging_risk_load_kw"),
        staging_forecast_2h_peak_kw=payload.get("staging_forecast_2h_peak_kw"),
        staging_reason=str(payload.get("staging_reason", "")),
        mild_weather_mode_active=bool(payload.get("mild_weather_mode_active", False)),
        confirmed_target_units=list(payload.get("confirmed_target_units", []) or []),
        last_chws_sp_action=str(payload.get("last_chws_sp_action", "init")),
        manual_field_chws_sp_config_mtime=payload.get("manual_field_chws_sp_config_mtime"),
        manual_field_chws_sp_value=payload.get("manual_field_chws_sp_value"),
        chwst_window_id=str(payload.get("chwst_window_id", "")),
        chwst_window_start_ts=int(payload.get("chwst_window_start_ts", -1)),
        chwst_window_end_ts=int(payload.get("chwst_window_end_ts", -1)),
        chwst_window_target_c=payload.get("chwst_window_target_c"),
        chwst_window_forecast_sample_count=int(payload.get("chwst_window_forecast_sample_count", 0)),
        chwst_window_forecast_p90_kw=payload.get("chwst_window_forecast_p90_kw"),
        chwst_window_units=list(payload.get("chwst_window_units", []) or []),
        chwst_window_effective_capacity_kw=payload.get("chwst_window_effective_capacity_kw"),
        chwst_window_capacity_utilization=payload.get("chwst_window_capacity_utilization"),
        chwst_window_current_chws_c=payload.get("chwst_window_current_chws_c"),
        chwst_window_current_chwr_c=payload.get("chwst_window_current_chwr_c"),
        chwst_window_delta_t_c=payload.get("chwst_window_delta_t_c"),
        chwst_window_current_load_kw=payload.get("chwst_window_current_load_kw"),
        chwst_window_estimated_chwr_c=payload.get("chwst_window_estimated_chwr_c"),
        chwst_window_reason=str(payload.get("chwst_window_reason", "")),
        chwst_window_safety_ts=int(payload.get("chwst_window_safety_ts", -1)),
        chwst_window_safety_reason=str(payload.get("chwst_window_safety_reason", "")),
        chwst_upstage_deferral_ts=int(payload.get("chwst_upstage_deferral_ts", -1)),
        chwst_upstage_deferral_window_id=str(
            payload.get("chwst_upstage_deferral_window_id", "")
        ),
        chwst_upstage_deferral_reason=str(
            payload.get("chwst_upstage_deferral_reason", "")
        ),
        chwst_transition_ts=int(payload.get("chwst_transition_ts", -1)),
        chwst_field_transition_ts=int(
            payload.get("chwst_field_transition_ts", -1)
        ),
        chwst_transition_from_c=payload.get("chwst_transition_from_c"),
        chwst_transition_to_c=payload.get("chwst_transition_to_c"),
        chwst_recommendation_change_ts=int(
            payload.get("chwst_recommendation_change_ts", -1)
        ),
        chwst_manual_field_reported_ts=int(
            payload.get("chwst_manual_field_reported_ts", -1)
        ),
        chwst_lock_anchor_ts=int(payload.get("chwst_lock_anchor_ts", -1)),
        chwst_lock_source=str(payload.get("chwst_lock_source", "")),
        chwst_lock_remaining_s=int(payload.get("chwst_lock_remaining_s", 0)),
        chwst_lock_safety_override=bool(
            payload.get("chwst_lock_safety_override", False)
        ),
        chwst_raise_votes=int(payload.get("chwst_raise_votes", 0)),
        chwst_lower_votes=int(payload.get("chwst_lower_votes", 0)),
        chwst_pressure_reasons=list(payload.get("chwst_pressure_reasons", []) or []),
        chwst_pressure_threshold_c=payload.get("chwst_pressure_threshold_c"),
        chwst_daily_cycle_id=str(payload.get("chwst_daily_cycle_id", "")),
        chwst_daily_lower_done=bool(payload.get("chwst_daily_lower_done", False)),
        chwst_daily_raise_done=bool(payload.get("chwst_daily_raise_done", False)),
        chwst_daily_safety_lock_7=bool(
            payload.get("chwst_daily_safety_lock_7", False)
        ),
        pending_chwst_target_c=payload.get("pending_chwst_target_c"),
        pending_chwst_reason=str(payload.get("pending_chwst_reason", "")),
        pending_chwst_executable_hold_c=payload.get(
            "pending_chwst_executable_hold_c"
        ),
        chwst_upstage_deferred_bucket=int(
            payload.get("chwst_upstage_deferred_bucket", -1)
        ),
        chwst_upstage_deferred_reason=str(
            payload.get("chwst_upstage_deferred_reason", "")
        ),
        chwst_upstage_deferred_target_c=payload.get(
            "chwst_upstage_deferred_target_c"
        ),
        chwst_upstage_deferral_active=bool(
            payload.get("chwst_upstage_deferral_active", False)
        ),
        one_large_capacity_relief_active=bool(
            payload.get("one_large_capacity_relief_active", False)
        ),
        one_large_capacity_relief_target_c=payload.get(
            "one_large_capacity_relief_target_c"
        ),
        pending_chiller_start=list(payload.get("pending_chiller_start", []) or []),
        pending_chiller_stop=list(payload.get("pending_chiller_stop", []) or []),
        prev_chiller_on=dict(payload.get("prev_chiller_on", {}) or {}),
    )


def load_supervisor_state(path: str | Path) -> Optional[SupervisorState]:
    state_path = Path(path)
    if not state_path.exists():
        return None

    try:
        return supervisor_state_from_dict(json.loads(state_path.read_text()))
    except Exception:
        return None


def save_supervisor_state(path: str | Path, state: SupervisorState) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(supervisor_state_to_dict(state), indent=2, ensure_ascii=False)
    )
