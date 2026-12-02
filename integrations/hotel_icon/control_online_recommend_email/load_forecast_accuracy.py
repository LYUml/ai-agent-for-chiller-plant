from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

import pandas as pd

HK_TZ = "Asia/Hong_Kong"
DEFAULT_MATCH_TOLERANCE = pd.Timedelta(minutes=20)


def _to_utc_ts(value: Any) -> pd.Timestamp:
    return pd.to_datetime(value, utc=True, errors="coerce")


def _iso_z(value: Any) -> str | None:
    ts = _to_utc_ts(value)
    if pd.isna(ts):
        return None
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _payload_hash(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def build_forecast_record(payload: Dict[str, Any]) -> Dict[str, Any]:
    seq = payload.get("load_pred_24h_seq_kw") or []
    times = payload.get("load_pred_24h_times_utc") or []
    if not seq or not times or len(seq) != len(times):
        raise ValueError("Payload does not contain a valid 24h forecast sequence.")

    issue_time_utc = _iso_z(payload.get("data_time_utc"))
    if not issue_time_utc:
        raise ValueError("Payload does not contain a valid data_time_utc.")

    target_times = [_iso_z(value) for value in times]
    forecast_loads = [_safe_float(value) for value in seq]
    valid_pairs = [
        (target_time, forecast_load)
        for target_time, forecast_load in zip(target_times, forecast_loads)
        if target_time is not None and forecast_load is not None
    ]
    if not valid_pairs:
        raise ValueError("Payload 24h forecast sequence has no valid points.")

    return {
        "issue_time_utc": issue_time_utc,
        "issue_time_hkt": _to_utc_ts(issue_time_utc).tz_convert(HK_TZ).strftime("%Y-%m-%dT%H:%M:%S%z"),
        "target_times_utc": [target_time for target_time, _ in valid_pairs],
        "forecast_load_kw": [forecast_load for _, forecast_load in valid_pairs],
        "current_load_kw": _safe_float(payload.get("load_kw")),
        "forecast_dt_s": _safe_float(payload.get("load_pred_24h_dt_s")),
        "model_path": payload.get("model_24h_path") or payload.get("model_path"),
        "prediction_source": payload.get("prediction_24h_source") or payload.get("prediction_source"),
        "payload_hash": _payload_hash(payload),
        "forecast_input": payload.get("load_pred_24h_input"),
    }


def load_forecast_history(path: str | Path) -> List[Dict[str, Any]]:
    history_path = Path(path)
    if not history_path.exists():
        return []

    rows: List[Dict[str, Any]] = []
    with history_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def append_forecast_history(path: str | Path, payload: Dict[str, Any]) -> bool:
    record = build_forecast_record(payload)
    history_path = Path(path)
    history_path.parent.mkdir(parents=True, exist_ok=True)

    existing_issue_times = {
        str(row.get("issue_time_utc"))
        for row in load_forecast_history(history_path)
        if row.get("issue_time_utc")
    }
    if record["issue_time_utc"] in existing_issue_times:
        return False

    with history_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True, sort_keys=True) + "\n")
    return True


def load_actual_history(path: str | Path) -> pd.DataFrame:
    history_path = Path(path)
    if not history_path.exists():
        return pd.DataFrame(columns=["datetime_utc", "load_kw"])

    rows: List[Dict[str, Any]] = []
    with history_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)

    if not rows:
        return pd.DataFrame(columns=["datetime_utc", "load_kw"])

    df = pd.DataFrame(rows)
    if "data_time_utc" in df.columns:
        dt = df["data_time_utc"].apply(lambda value: pd.to_datetime(value, utc=True, errors="coerce"))
    elif "ts" in df.columns:
        dt = pd.to_datetime(df["ts"], unit="s", utc=True, errors="coerce")
    else:
        return pd.DataFrame(columns=["datetime_utc", "load_kw"])

    out = pd.DataFrame(
        {
            "datetime_utc": dt,
            "load_kw": pd.to_numeric(df.get("load_kw"), errors="coerce"),
        }
    )
    out = out.dropna(subset=["datetime_utc", "load_kw"])
    out = out[out["load_kw"] > 0]
    return out.sort_values("datetime_utc").drop_duplicates("datetime_utc").reset_index(drop=True)


def forecast_record_to_frame(record: Dict[str, Any]) -> pd.DataFrame:
    times = record.get("target_times_utc") or []
    values = record.get("forecast_load_kw") or []
    if not times or not values or len(times) != len(values):
        return pd.DataFrame(columns=["target_time_utc", "forecast_kw"])
    frame = pd.DataFrame(
        {
            "target_time_utc": pd.to_datetime(times, utc=True, errors="coerce"),
            "forecast_kw": pd.to_numeric(values, errors="coerce"),
        }
    )
    return frame.dropna(subset=["target_time_utc", "forecast_kw"]).sort_values("target_time_utc").reset_index(drop=True)


def _completed_records(forecast_history: Iterable[Dict[str, Any]], as_of_utc: pd.Timestamp) -> List[Dict[str, Any]]:
    completed: List[Dict[str, Any]] = []
    as_of = _to_utc_ts(as_of_utc)
    for record in forecast_history:
        forecast = forecast_record_to_frame(record)
        if forecast.empty:
            continue
        issue_time = _to_utc_ts(record.get("issue_time_utc"))
        if pd.isna(issue_time):
            continue
        if forecast["target_time_utc"].max() <= as_of:
            completed.append(record)
    completed.sort(key=lambda row: _to_utc_ts(row.get("issue_time_utc")))
    return completed


def _match_forecast_actual(
    forecast: pd.DataFrame,
    actual_history: pd.DataFrame,
    tolerance: pd.Timedelta = DEFAULT_MATCH_TOLERANCE,
) -> pd.DataFrame:
    if forecast.empty or actual_history.empty:
        return pd.DataFrame(columns=["target_time_utc", "forecast_kw", "actual_kw"])

    actual = actual_history.rename(columns={"datetime_utc": "actual_time_utc", "load_kw": "actual_kw"})
    # Sensor and forecast sources may use different datetime resolutions.
    forecast = forecast.assign(target_time_utc=pd.to_datetime(forecast["target_time_utc"], utc=True).dt.as_unit("ns"))
    actual = actual.assign(actual_time_utc=pd.to_datetime(actual["actual_time_utc"], utc=True).dt.as_unit("ns"))
    matched = pd.merge_asof(
        forecast.sort_values("target_time_utc"),
        actual.sort_values("actual_time_utc"),
        left_on="target_time_utc",
        right_on="actual_time_utc",
        direction="nearest",
        tolerance=tolerance,
    )
    return matched.dropna(subset=["actual_kw"]).reset_index(drop=True)


def _mape_pct(forecast_kw: pd.Series, actual_kw: pd.Series) -> float | None:
    actual = pd.to_numeric(actual_kw, errors="coerce")
    forecast = pd.to_numeric(forecast_kw, errors="coerce")
    valid = actual > 0
    if not valid.any():
        return None
    return float(((forecast[valid] - actual[valid]).abs() / actual[valid]).mean() * 100.0)


def _horizon_mape(
    records: List[Dict[str, Any]],
    actual_history: pd.DataFrame,
    as_of_utc: pd.Timestamp,
    tolerance: pd.Timedelta,
) -> Dict[str, float | None]:
    horizons = {
        "1h": pd.Timedelta(hours=1),
        "6h": pd.Timedelta(hours=6),
        "12h": pd.Timedelta(hours=12),
        "24h": pd.Timedelta(hours=24),
    }
    values: Dict[str, float | None] = {}
    as_of = _to_utc_ts(as_of_utc)

    for label, lead in horizons.items():
        pairs: List[Dict[str, float]] = []
        for record in records:
            issue_time = _to_utc_ts(record.get("issue_time_utc"))
            forecast = forecast_record_to_frame(record)
            if pd.isna(issue_time) or forecast.empty:
                continue
            target = issue_time + lead
            if target > as_of:
                continue
            nearest_idx = (forecast["target_time_utc"] - target).abs().idxmin()
            nearest = forecast.loc[int(nearest_idx)]
            if abs(nearest["target_time_utc"] - target) > tolerance:
                continue
            matched = _match_forecast_actual(pd.DataFrame([nearest]), actual_history, tolerance=tolerance)
            if matched.empty:
                continue
            pairs.append(
                {
                    "forecast_kw": float(matched.loc[0, "forecast_kw"]),
                    "actual_kw": float(matched.loc[0, "actual_kw"]),
                }
            )
        if not pairs:
            values[label] = None
            continue
        pair_df = pd.DataFrame(pairs)
        values[label] = _mape_pct(pair_df["forecast_kw"], pair_df["actual_kw"])
    return values


def compute_accuracy_summary(
    forecast_history: Iterable[Dict[str, Any]],
    actual_history: pd.DataFrame,
    as_of_utc: Any,
    min_coverage: float = 0.2,
    tolerance: pd.Timedelta = DEFAULT_MATCH_TOLERANCE,
) -> Dict[str, Any]:
    records = list(forecast_history)
    if not records:
        return {"available": False, "reason": "no stored previous forecast"}

    as_of = _to_utc_ts(as_of_utc)
    horizon_mape = _horizon_mape(records, actual_history, as_of, tolerance)
    completed = _completed_records(records, as_of)
    if not completed:
        return {
            "available": False,
            "reason": "no completed previous forecast",
            "horizon_mape_pct": horizon_mape,
        }

    selected = completed[-1]
    forecast = forecast_record_to_frame(selected)
    matched = _match_forecast_actual(forecast, actual_history, tolerance=tolerance)
    expected_points = int(len(forecast))
    matched_points = int(len(matched))
    coverage_pct = (matched_points / expected_points * 100.0) if expected_points else 0.0

    if expected_points == 0 or matched_points == 0:
        return {
            "available": False,
            "reason": "no matched actual load data",
            "issue_time_utc": selected.get("issue_time_utc"),
            "matched_points": matched_points,
            "expected_points": expected_points,
            "coverage_pct": coverage_pct,
            "horizon_mape_pct": horizon_mape,
        }
    if matched_points / expected_points < min_coverage:
        return {
            "available": False,
            "reason": "actual load coverage below threshold",
            "issue_time_utc": selected.get("issue_time_utc"),
            "matched_points": matched_points,
            "expected_points": expected_points,
            "coverage_pct": coverage_pct,
            "horizon_mape_pct": horizon_mape,
        }

    matched["error_kw"] = matched["forecast_kw"] - matched["actual_kw"]
    forecast_peak = matched.loc[int(matched["forecast_kw"].idxmax())]
    actual_peak = matched.loc[int(matched["actual_kw"].idxmax())]
    bias_kw = float(matched["error_kw"].mean())

    return {
        "available": True,
        "issue_time_utc": selected.get("issue_time_utc"),
        "mape_pct": _mape_pct(matched["forecast_kw"], matched["actual_kw"]),
        "mae_kw": float(matched["error_kw"].abs().mean()),
        "bias_kw": bias_kw,
        "bias_label": "High" if bias_kw > 1e-6 else "Low" if bias_kw < -1e-6 else "Neutral",
        "peak_error_kw": float(forecast_peak["forecast_kw"] - actual_peak["actual_kw"]),
        "peak_time_error_min": int(
            round((forecast_peak["target_time_utc"] - actual_peak["target_time_utc"]).total_seconds() / 60.0)
        ),
        "matched_points": matched_points,
        "expected_points": expected_points,
        "coverage_pct": coverage_pct,
        "forecast_actual_frame": matched[
            ["target_time_utc", "forecast_kw", "actual_time_utc", "actual_kw"]
        ].copy(),
        "horizon_mape_pct": horizon_mape,
    }
