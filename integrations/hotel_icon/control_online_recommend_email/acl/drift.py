from __future__ import annotations

from typing import Any, Iterable

import pandas as pd

HK_TZ = "Asia/Hong_Kong"


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _actual_on_label(row: dict[str, Any]) -> str:
    actual_on = row.get("actual_on")
    if isinstance(actual_on, list):
        return "+".join(sorted(str(unit) for unit in actual_on)) or "off"
    actual_map = row.get("actual_on_map")
    if isinstance(actual_map, dict):
        units = [str(unit) for unit, flag in actual_map.items() if int(flag or 0) == 1]
        return "+".join(sorted(units)) or "off"
    return str(actual_on or "unknown")


def build_recommendation_frame(records: Iterable[dict[str, Any]]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for record in records:
        ts = pd.to_datetime(record.get("data_time_utc") or record.get("datetime_utc"), utc=True, errors="coerce")
        load_kw = _safe_float(record.get("load_kw"))
        if pd.isna(ts) or load_kw is None:
            continue
        rows.append(
            {
                "datetime_utc": ts,
                "datetime_hkt": ts.tz_convert(HK_TZ),
                "load_kw": load_kw,
                "field_chws_sp_c": _safe_float(record.get("field_chws_sp_c")),
                "recommended_chws_sp_c": _safe_float(record.get("recommended_chws_sp_c")),
                "chws_sp_action": str(record.get("chws_sp_action") or ""),
                "actual_on_label": _actual_on_label(record),
                "temp": _safe_float(record.get("temp")),
                "rhum": _safe_float(record.get("rhum")),
            }
        )
    if not rows:
        return pd.DataFrame(
            columns=[
                "datetime_utc",
                "datetime_hkt",
                "load_kw",
                "field_chws_sp_c",
                "recommended_chws_sp_c",
                "chws_sp_action",
                "actual_on_label",
                "temp",
                "rhum",
            ]
        )
    return pd.DataFrame(rows).sort_values("datetime_utc").drop_duplicates("datetime_utc").reset_index(drop=True)


def build_forecast_error_frame(
    forecast_history: Iterable[dict[str, Any]],
    recommendation_frame: pd.DataFrame,
    tolerance: pd.Timedelta = pd.Timedelta(minutes=30),
) -> pd.DataFrame:
    forecast_rows: list[dict[str, Any]] = []
    for record in forecast_history:
        issue_time = pd.to_datetime(record.get("issue_time_utc"), utc=True, errors="coerce")
        target_times = record.get("target_times_utc") or []
        forecast_values = record.get("forecast_load_kw") or []
        if pd.isna(issue_time) or len(target_times) != len(forecast_values):
            continue
        for target_time, forecast_kw in zip(target_times, forecast_values):
            ts = pd.to_datetime(target_time, utc=True, errors="coerce")
            value = _safe_float(forecast_kw)
            if pd.isna(ts) or value is None:
                continue
            forecast_rows.append({"target_time_utc": ts, "issue_time_utc": issue_time, "forecast_kw": value})

    if not forecast_rows or recommendation_frame.empty:
        return pd.DataFrame(columns=["datetime_utc", "forecast_kw", "actual_kw", "abs_error_kw", "ape_pct"])

    forecasts = pd.DataFrame(forecast_rows).sort_values(["target_time_utc", "issue_time_utc"])
    forecasts = forecasts.drop_duplicates("target_time_utc", keep="last")
    actuals = recommendation_frame[["datetime_utc", "load_kw"]].rename(
        columns={"datetime_utc": "actual_time_utc", "load_kw": "actual_kw"}
    )
    forecasts["target_time_utc"] = forecasts["target_time_utc"].dt.as_unit("ns")
    actuals["actual_time_utc"] = actuals["actual_time_utc"].dt.as_unit("ns")
    matched = pd.merge_asof(
        forecasts.sort_values("target_time_utc"),
        actuals.sort_values("actual_time_utc"),
        left_on="target_time_utc",
        right_on="actual_time_utc",
        direction="nearest",
        tolerance=tolerance,
    ).dropna(subset=["actual_kw"])
    if matched.empty:
        return pd.DataFrame(columns=["datetime_utc", "forecast_kw", "actual_kw", "abs_error_kw", "ape_pct"])
    matched["abs_error_kw"] = (matched["forecast_kw"] - matched["actual_kw"]).abs()
    matched["ape_pct"] = matched["abs_error_kw"] / matched["actual_kw"].clip(lower=1.0) * 100.0
    return matched.rename(columns={"actual_time_utc": "datetime_utc"})[
        ["datetime_utc", "forecast_kw", "actual_kw", "abs_error_kw", "ape_pct"]
    ].reset_index(drop=True)


def _range_score(series: pd.Series, scale: float) -> float:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return 0.0
    return float((values.max() - values.min()) / max(scale, 1e-9))


def _window_label(start_utc: pd.Timestamp, end_utc: pd.Timestamp) -> str:
    start_hkt = start_utc.tz_convert(HK_TZ)
    end_hkt = end_utc.tz_convert(HK_TZ)
    return f"{start_hkt:%Y-%m-%d %H:%M}-{end_hkt:%H:%M} HKT"


def build_window_drift_report(
    recommendation_frame: pd.DataFrame,
    forecast_error_frame: pd.DataFrame,
    window_hours: int = 2,
) -> pd.DataFrame:
    if recommendation_frame.empty:
        return pd.DataFrame(
            columns=[
                "window_label",
                "start_utc",
                "end_utc",
                "sample_count",
                "weather_drift_score",
                "load_drift_score",
                "operation_drift_score",
                "prediction_error_score",
                "control_relevance_score",
                "total_drift_score",
            ]
        )

    hours = max(1, int(window_hours))
    freq = f"{hours}h"
    rec = recommendation_frame.copy()
    rec["window_start_utc"] = rec["datetime_utc"].dt.floor(freq)

    err = forecast_error_frame.copy()
    if not err.empty:
        err["window_start_utc"] = pd.to_datetime(err["datetime_utc"], utc=True).dt.floor(freq)
        error_by_window = err.groupby("window_start_utc")["ape_pct"].mean()
    else:
        error_by_window = pd.Series(dtype=float)

    rows: list[dict[str, Any]] = []
    for start, group in rec.groupby("window_start_utc", sort=True):
        start = pd.Timestamp(start)
        end = start + pd.Timedelta(hours=hours)
        mean_load = pd.to_numeric(group["load_kw"], errors="coerce").mean()
        load_scale = max(float(mean_load) if pd.notna(mean_load) else 1.0, 1.0)
        load_drift = _range_score(group["load_kw"], load_scale)
        temp_drift = _range_score(group.get("temp", pd.Series(dtype=float)), 5.0)
        rhum_drift = _range_score(group.get("rhum", pd.Series(dtype=float)), 20.0)
        weather_drift = temp_drift + rhum_drift
        combo_changes = max(int(group["actual_on_label"].nunique(dropna=True)) - 1, 0)
        setpoint_drift = _range_score(group["field_chws_sp_c"], 1.0)
        operation_drift = float(combo_changes + setpoint_drift)
        action_values = {value for value in group["chws_sp_action"].dropna().astype(str) if value and value != "hold"}
        control_relevance = float(bool(action_values) or setpoint_drift > 0)
        prediction_error = float(error_by_window.get(start, 0.0) or 0.0) / 10.0
        total = weather_drift + load_drift + operation_drift + prediction_error + control_relevance
        rows.append(
            {
                "window_label": _window_label(start, end),
                "start_utc": start.isoformat(),
                "end_utc": end.isoformat(),
                "sample_count": int(len(group)),
                "mean_load_kw": float(mean_load) if pd.notna(mean_load) else 0.0,
                "weather_drift_score": round(weather_drift, 6),
                "load_drift_score": round(load_drift, 6),
                "operation_drift_score": round(operation_drift, 6),
                "prediction_error_score": round(prediction_error, 6),
                "control_relevance_score": round(control_relevance, 6),
                "total_drift_score": round(float(total), 6),
            }
        )
    return pd.DataFrame(rows)
