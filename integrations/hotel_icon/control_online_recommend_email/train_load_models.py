#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
import requests


CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = CURRENT_DIR.parent
MODEL_DIR = CURRENT_DIR / "models"
DEFAULT_LOCAL_CSV = PROJECT_DIR / "historical data" / "12:2:2025-20:3:2026.csv"
DEFAULT_OLD_MODEL = MODEL_DIR / "XGB_1h_4pts_Load_Forecast_HK.pkl"
DEFAULT_MODEL_1H_V2 = MODEL_DIR / "XGB_1h_4pts_Load_Forecast_HK_v2.pkl"
DEFAULT_MODEL_24H = MODEL_DIR / "XGB_24h_96pts_Load_Forecast_HK.pkl"
DEFAULT_REPORT = MODEL_DIR / "load_forecast_training_report.json"

DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_BUCKET = ""
DEFAULT_TOKEN = ""
DEFAULT_MEASUREMENT = "bacnet_points"
DEFAULT_PRIMARY_LOAD_POINT = "B4F-CH-TOTKW"
DEFAULT_BACKUP_LOAD_POINT = "Hotel icon Point Transfer NEW:TOTKW"
DEFAULT_LOAD_COL = "PSYB4CHPCHDWCLD"

WEATHER_COLS = ["temp", "rhum"]
FEATURE_VERSION = "load_lag_current_time_future_weather_v1"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train Hotel Icon 1h and 24h load forecast models."
    )
    parser.add_argument("--local-csv", default=str(DEFAULT_LOCAL_CSV))
    parser.add_argument("--local-load-col", default=DEFAULT_LOAD_COL)
    parser.add_argument("--history", type=int, default=24)
    parser.add_argument("--freq", default="15min")
    parser.add_argument("--validation-fraction", type=float, default=0.2)
    parser.add_argument("--min-load-kw", type=float, default=0.0)
    parser.add_argument("--max-load-kw", type=float, default=6000.0)
    parser.add_argument("--skip-influx", action="store_true")
    parser.add_argument("--require-influx", action="store_true")
    parser.add_argument("--influx-url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--influx-org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--influx-bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET))
    parser.add_argument("--influx-token", default=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN))
    parser.add_argument("--influx-measurement", default=os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_MEASUREMENT))
    parser.add_argument("--influx-days", type=int, default=90)
    parser.add_argument("--primary-load-point", default=DEFAULT_PRIMARY_LOAD_POINT)
    parser.add_argument("--backup-load-point", default=DEFAULT_BACKUP_LOAD_POINT)
    parser.add_argument("--weather-lat", type=float, default=22.3009)
    parser.add_argument("--weather-lon", type=float, default=114.1773)
    parser.add_argument("--weather-alt", type=float, default=10.0)
    parser.add_argument("--weather-station-limit", type=int, default=8)
    parser.add_argument("--default-weather-temp-c", type=float, default=28.0)
    parser.add_argument("--default-weather-rhum", type=float, default=80.0)
    parser.add_argument("--n-estimators-1h", type=int, default=500)
    parser.add_argument("--n-estimators-24h", type=int, default=300)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--max-depth", type=int, default=6)
    parser.add_argument("--subsample", type=float, default=0.8)
    parser.add_argument("--colsample-bytree", type=float, default=0.8)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--model-1h-output", default=str(DEFAULT_MODEL_1H_V2))
    parser.add_argument("--model-24h-output", default=str(DEFAULT_MODEL_24H))
    parser.add_argument("--old-model-path", default=str(DEFAULT_OLD_MODEL))
    parser.add_argument("--old-model-24h-path", default=str(DEFAULT_MODEL_24H))
    parser.add_argument("--report-output", default=str(DEFAULT_REPORT))
    parser.add_argument(
        "--activation-improvement",
        type=float,
        default=0.05,
        help="Required relative MAE or RMSE improvement before replacing the online 1h model.",
    )
    parser.add_argument("--no-activate", action="store_true")
    parser.add_argument(
        "--max-training-rows",
        type=int,
        default=0,
        help="Optional tail-row limit for quick smoke training. 0 means use all rows.",
    )
    return parser


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except Exception:
        return None


def load_local_history(path: str | Path, load_col: str) -> pd.DataFrame:
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(csv_path)

    df = pd.read_csv(csv_path, usecols=lambda col: col in {"Date", "Time", load_col})
    missing = {"Date", "Time", load_col} - set(df.columns)
    if missing:
        raise ValueError(f"Local CSV missing required columns: {sorted(missing)}")

    local_time = pd.to_datetime(
        df["Date"].astype(str).str.strip() + " " + df["Time"].astype(str).str.strip(),
        dayfirst=True,
        errors="coerce",
    )
    out = pd.DataFrame(
        {
            "datetime_utc": local_time.dt.tz_localize("Asia/Hong_Kong", nonexistent="shift_forward").dt.tz_convert("UTC"),
            "load_kw": pd.to_numeric(df[load_col], errors="coerce"),
            "source": "local_csv",
        }
    )
    return out.dropna(subset=["datetime_utc", "load_kw"]).reset_index(drop=True)


def read_influx_load_history(args: argparse.Namespace) -> pd.DataFrame:
    points = [args.primary_load_point, args.backup_load_point]
    quoted = json.dumps(points)
    flux = f"""
from(bucket: "{args.influx_bucket}")
  |> range(start: -{int(args.influx_days)}d)
  |> filter(fn: (r) => r._measurement == "{args.influx_measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted}))
  |> aggregateWindow(every: 15m, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
    response = requests.post(
        f"{args.influx_url.rstrip('/')}/api/v2/query",
        params={"org": args.influx_org},
        headers={
            "Authorization": f"Token {args.influx_token}",
            "Accept": "application/csv",
            "Content-Type": "application/vnd.flux",
        },
        data=flux.encode("utf-8"),
        timeout=60,
    )
    response.raise_for_status()
    df = pd.read_csv(StringIO(response.text), comment="#")
    if df.empty:
        raise RuntimeError("Influx load query returned no rows")

    drop_cols = [col for col in df.columns if col in {"result", "table"} or str(col).startswith("Unnamed:")]
    df = df.drop(columns=drop_cols)
    df["datetime_utc"] = pd.to_datetime(df["_time"], utc=True, errors="coerce")
    primary = pd.to_numeric(df.get(args.primary_load_point), errors="coerce")
    backup = pd.to_numeric(df.get(args.backup_load_point), errors="coerce")
    out = pd.DataFrame(
        {
            "datetime_utc": df["datetime_utc"],
            "load_kw": primary.combine_first(backup),
            "source": "influx",
        }
    )
    return out.dropna(subset=["datetime_utc", "load_kw"]).reset_index(drop=True)


def clean_and_combine_load(local_df: pd.DataFrame, influx_df: Optional[pd.DataFrame], args: argparse.Namespace) -> pd.DataFrame:
    frames = [local_df]
    if influx_df is not None and not influx_df.empty:
        frames.append(influx_df)
    combined = pd.concat(frames, ignore_index=True, sort=False)
    combined["datetime_utc"] = pd.to_datetime(combined["datetime_utc"], utc=True, errors="coerce")
    combined["load_kw"] = pd.to_numeric(combined["load_kw"], errors="coerce")
    combined = combined.dropna(subset=["datetime_utc", "load_kw"])
    combined = combined[(combined["load_kw"] >= args.min_load_kw) & (combined["load_kw"] <= args.max_load_kw)]

    combined["_source_priority"] = combined["source"].map({"local_csv": 0, "influx": 1}).fillna(0)
    combined = combined.sort_values(["datetime_utc", "_source_priority"]).drop_duplicates(
        subset=["datetime_utc"],
        keep="last",
    )
    combined = combined.drop(columns=["_source_priority"]).sort_values("datetime_utc")

    full_index = pd.date_range(
        combined["datetime_utc"].min().floor(args.freq),
        combined["datetime_utc"].max().ceil(args.freq),
        freq=args.freq,
        tz="UTC",
    )
    regular = combined.set_index("datetime_utc").reindex(full_index)
    regular.index.name = "datetime_utc"
    regular["source"] = regular["source"].fillna("missing")
    return regular.reset_index()


def fetch_meteostat_weather(
    start_utc: pd.Timestamp,
    end_utc: pd.Timestamp,
    args: argparse.Namespace,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    try:
        from meteostat import Point, config, hourly, stations

        cache_dir = CURRENT_DIR / "runtime" / "meteostat-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        config.cache_directory = str(cache_dir)
        config.cache_enable = True

        point = Point(args.weather_lat, args.weather_lon, args.weather_alt)
        stations_df = stations.nearby(point)
        if stations_df is None or len(stations_df) == 0:
            raise RuntimeError("meteostat returned no nearby stations")
        if "distance" in stations_df.columns:
            stations_df = stations_df.sort_values("distance")

        errors: List[str] = []
        for station_id, station_row in stations_df.head(max(1, args.weather_station_limit)).iterrows():
            try:
                raw = hourly(
                    station_id,
                    start_utc.to_pydatetime(),
                    end_utc.to_pydatetime(),
                    timezone="UTC",
                ).fetch()
                if raw is None or raw.empty:
                    raise RuntimeError("no hourly rows")
                weather = raw.reset_index()
                time_col = "time" if "time" in weather.columns else weather.columns[0]
                weather["datetime_utc"] = pd.to_datetime(weather[time_col], utc=True, errors="coerce")
                if "temp" not in weather.columns or "rhum" not in weather.columns:
                    raise RuntimeError("missing temp/rhum columns")
                weather = weather[["datetime_utc", "temp", "rhum"]].copy()
                weather["temp"] = pd.to_numeric(weather["temp"], errors="coerce")
                weather["rhum"] = pd.to_numeric(weather["rhum"], errors="coerce")
                weather = weather.dropna(subset=["datetime_utc", "temp", "rhum"]).drop_duplicates("datetime_utc")
                if weather.empty:
                    raise RuntimeError("all weather rows are empty")
                meta = {
                    "weather_source": "meteostat",
                    "weather_station_id": str(station_id),
                    "weather_station_name": station_row.get("name"),
                    "weather_station_distance_m": station_row.get("distance"),
                }
                return weather.sort_values("datetime_utc").reset_index(drop=True), meta
            except Exception as exc:
                errors.append(f"{station_id}: {exc}")
        raise RuntimeError(" | ".join(errors[-5:]))
    except Exception as exc:
        idx = pd.date_range(start_utc.floor("h"), end_utc.ceil("h"), freq="1h", tz="UTC")
        return pd.DataFrame(
            {
                "datetime_utc": idx,
                "temp": float(args.default_weather_temp_c),
                "rhum": float(args.default_weather_rhum),
            }
        ), {
            "weather_source": "default_weather",
            "weather_error": str(exc),
            "weather_default_temp_c": float(args.default_weather_temp_c),
            "weather_default_rhum": float(args.default_weather_rhum),
        }


def interpolate_weather_at_times(weather: pd.DataFrame, times: pd.Series | pd.DatetimeIndex) -> pd.DataFrame:
    lookup_index = pd.DatetimeIndex(pd.to_datetime(times, utc=True, errors="coerce"))
    base = (
        weather[["datetime_utc", "temp", "rhum"]]
        .dropna(subset=["datetime_utc", "temp", "rhum"])
        .drop_duplicates("datetime_utc")
        .sort_values("datetime_utc")
        .set_index("datetime_utc")
    )
    full_index = base.index.union(lookup_index).sort_values()
    aligned = base.reindex(full_index)
    aligned[WEATHER_COLS] = aligned[WEATHER_COLS].interpolate(method="time").ffill().bfill()
    return aligned.reindex(lookup_index)[WEATHER_COLS].reset_index(drop=True)


def target_minutes(horizon: int) -> List[int]:
    return [15 * (idx + 1) for idx in range(horizon)]


def add_time_features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    ts = pd.to_datetime(out["datetime_utc"], utc=True, errors="coerce")
    hour = ts.dt.hour + ts.dt.minute / 60.0
    out["hour_sin"] = np.sin(2 * np.pi * hour / 24.0)
    out["hour_cos"] = np.cos(2 * np.pi * hour / 24.0)
    out["dow_sin"] = np.sin(2 * np.pi * ts.dt.dayofweek / 7.0)
    out["dow_cos"] = np.cos(2 * np.pi * ts.dt.dayofweek / 7.0)
    out["month_sin"] = np.sin(2 * np.pi * (ts.dt.month - 1) / 12.0)
    out["month_cos"] = np.cos(2 * np.pi * (ts.dt.month - 1) / 12.0)
    return out


def build_supervised_frame(
    load_df: pd.DataFrame,
    weather_df: pd.DataFrame,
    history: int,
    horizon: int,
) -> Tuple[pd.DataFrame, List[str], List[str], List[int]]:
    work = load_df.copy()
    work["load_kw"] = pd.to_numeric(work["load_kw"], errors="coerce")
    for idx in range(1, history + 1):
        work[f"load_lag_{idx}"] = work["load_kw"].shift(idx)
    work = add_time_features(work)

    minutes = target_minutes(horizon)
    current_weather = interpolate_weather_at_times(weather_df, work["datetime_utc"])
    work["temp"] = current_weather["temp"]
    work["rhum"] = current_weather["rhum"]

    future_columns: Dict[str, Any] = {}
    for minute in minutes:
        future_weather = interpolate_weather_at_times(
            weather_df,
            pd.to_datetime(work["datetime_utc"], utc=True) + pd.Timedelta(minutes=minute),
        )
        future_columns[f"temp_t+{minute}"] = future_weather["temp"].to_numpy()
        future_columns[f"rhum_t+{minute}"] = future_weather["rhum"].to_numpy()
        future_columns[f"y_t+{minute}"] = work["load_kw"].shift(-(minute // 15)).to_numpy()
    if future_columns:
        work = pd.concat([work, pd.DataFrame(future_columns, index=work.index)], axis=1)

    feature_cols = (
        ["load_kw"]
        + [f"load_lag_{idx}" for idx in range(1, history + 1)]
        + ["hour_sin", "hour_cos", "dow_sin", "dow_cos", "month_sin", "month_cos"]
        + [f"{col}_t+{minute}" for minute in minutes for col in WEATHER_COLS]
    )
    target_cols = [f"y_t+{minute}" for minute in minutes]
    model_df = work.dropna(subset=feature_cols + target_cols).reset_index(drop=True)
    return model_df, feature_cols, target_cols, minutes


def split_train_validation(df: pd.DataFrame, validation_fraction: float) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if df.empty:
        raise RuntimeError("No training rows after feature construction")
    fraction = min(max(validation_fraction, 0.05), 0.5)
    split_idx = int(len(df) * (1.0 - fraction))
    split_idx = min(max(split_idx, 1), len(df) - 1)
    return df.iloc[:split_idx].copy(), df.iloc[split_idx:].copy()


def make_xgb_model(args: argparse.Namespace, n_estimators: int) -> Any:
    from sklearn.multioutput import MultiOutputRegressor
    from xgboost import XGBRegressor

    estimator = XGBRegressor(
        objective="reg:squarederror",
        n_estimators=int(n_estimators),
        learning_rate=float(args.learning_rate),
        max_depth=int(args.max_depth),
        subsample=float(args.subsample),
        colsample_bytree=float(args.colsample_bytree),
        random_state=int(args.random_state),
        n_jobs=-1,
    )
    return MultiOutputRegressor(estimator)


def fit_model(
    train_df: pd.DataFrame,
    feature_cols: List[str],
    target_cols: List[str],
    args: argparse.Namespace,
    n_estimators: int,
    sample_weight: Optional[np.ndarray] = None,
) -> Any:
    model = make_xgb_model(args, n_estimators=n_estimators)
    fit_kwargs: Dict[str, Any] = {}
    if sample_weight is not None:
        fit_kwargs["sample_weight"] = np.asarray(sample_weight, dtype=float)
    model.fit(
        train_df[feature_cols].to_numpy(dtype=float),
        train_df[target_cols].to_numpy(dtype=float),
        **fit_kwargs,
    )
    return model


def calc_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    error = y_pred - y_true
    return {
        "mae_kw": float(np.mean(np.abs(error))),
        "rmse_kw": float(math.sqrt(np.mean(error**2))),
        "bias_kw": float(np.mean(error)),
    }


def calc_horizon_metrics(y_true: np.ndarray, y_pred: np.ndarray, target_minutes: List[int]) -> Dict[str, Dict[str, float]]:
    true = np.asarray(y_true, dtype=float)
    pred = np.asarray(y_pred, dtype=float)
    horizon = min(true.shape[1], pred.shape[1], len(target_minutes))
    out: Dict[str, Dict[str, float]] = {}
    for idx in range(horizon):
        minute = int(target_minutes[idx])
        out[f"t+{minute}min"] = calc_metrics(true[:, [idx]], pred[:, [idx]])
    return out


def evaluate_model(model: Any, valid_df: pd.DataFrame, feature_cols: List[str], target_cols: List[str]) -> Dict[str, float]:
    y_true = valid_df[target_cols].to_numpy(dtype=float)
    y_pred = np.asarray(model.predict(valid_df[feature_cols].to_numpy(dtype=float)), dtype=float)
    y_pred = np.maximum(y_pred, 0.0)
    return calc_metrics(y_true, y_pred)


def evaluate_old_model(old_model_path: str | Path, valid_df: pd.DataFrame, target_cols: List[str]) -> Optional[Dict[str, float]]:
    path = Path(old_model_path)
    if not path.exists():
        return None
    try:
        sys.path.insert(0, str(CURRENT_DIR))
        from models.load_forecaster import XGBLoadForecaster

        forecaster = XGBLoadForecaster(str(path))
        seqs: List[List[float]] = []
        for _, row in valid_df.iterrows():
            pred = forecaster.predict_from_row(row.to_dict())
            seqs.append(pred["load_pred_seq_kw"][: len(target_cols)])
        y_pred = np.asarray(seqs, dtype=float)
        y_true = valid_df[target_cols].to_numpy(dtype=float)
        return calc_metrics(y_true, y_pred)
    except Exception as exc:
        return {"error": str(exc)}


def predict_old_model(old_model_path: str | Path, valid_df: pd.DataFrame, horizon: int) -> Optional[np.ndarray]:
    path = Path(old_model_path)
    if not path.exists():
        return None
    sys.path.insert(0, str(CURRENT_DIR))
    from models.load_forecaster import XGBLoadForecaster

    forecaster = XGBLoadForecaster(str(path))
    seqs: List[List[float]] = []
    for _, row in valid_df.iterrows():
        pred = forecaster.predict_from_row(row.to_dict())
        seqs.append(pred["load_pred_seq_kw"][:horizon])
    return np.asarray(seqs, dtype=float)


def evaluate_old_model_detailed(
    old_model_path: str | Path,
    valid_df: pd.DataFrame,
    target_cols: List[str],
    minutes: List[int],
) -> Dict[str, Any] | None:
    try:
        y_pred = predict_old_model(old_model_path, valid_df, len(target_cols))
        if y_pred is None:
            return None
        y_true = valid_df[target_cols].to_numpy(dtype=float)
        return {
            "overall": calc_metrics(y_true, y_pred),
            "by_horizon": calc_horizon_metrics(y_true, y_pred, minutes),
        }
    except Exception as exc:
        return {"error": str(exc)}


def evaluate_model_detailed(
    model: Any,
    valid_df: pd.DataFrame,
    feature_cols: List[str],
    target_cols: List[str],
    minutes: List[int],
) -> Dict[str, Any]:
    y_true = valid_df[target_cols].to_numpy(dtype=float)
    y_pred = np.asarray(model.predict(valid_df[feature_cols].to_numpy(dtype=float)), dtype=float)
    y_pred = np.maximum(y_pred, 0.0)
    return {
        "overall": calc_metrics(y_true, y_pred),
        "by_horizon": calc_horizon_metrics(y_true, y_pred, minutes),
    }


def save_model_bundle(
    path: str | Path,
    model: Any,
    history: int,
    horizon: int,
    feature_cols: List[str],
    minutes: List[int],
    source_meta: Dict[str, Any],
) -> None:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "model": model,
        "history": int(history),
        "horizon": int(horizon),
        "freq": "15min",
        "pred_dt_s": 15 * 60,
        "load_col": "load_kw",
        "weather_cols": WEATHER_COLS,
        "target_minutes": minutes,
        "target_steps": [f"t+{minute}min" for minute in minutes],
        "feature_columns": feature_cols,
        "feature_version": FEATURE_VERSION,
        "trained_at_utc": pd.Timestamp.utcnow().isoformat(),
        "source_meta": source_meta,
    }
    joblib.dump(bundle, out_path)


def maybe_activate_model(
    old_model_path: str | Path,
    new_model_path: str | Path,
    old_metrics: Optional[Dict[str, Any]],
    new_metrics: Dict[str, float],
    min_improvement: float,
    activate: bool,
) -> Dict[str, Any]:
    result = {
        "activated": False,
        "reason": "activation_disabled" if not activate else "not_better",
        "backup_path": None,
    }
    if not activate:
        return result
    if not old_metrics or "error" in old_metrics:
        result["reason"] = "old_model_metrics_unavailable"
        return result

    old_mae = _safe_float(old_metrics.get("mae_kw"))
    old_rmse = _safe_float(old_metrics.get("rmse_kw"))
    if not old_mae or not old_rmse:
        result["reason"] = "old_model_metrics_invalid"
        return result

    mae_improvement = (old_mae - new_metrics["mae_kw"]) / old_mae
    rmse_improvement = (old_rmse - new_metrics["rmse_kw"]) / old_rmse
    result["mae_improvement_ratio"] = float(mae_improvement)
    result["rmse_improvement_ratio"] = float(rmse_improvement)
    if mae_improvement < min_improvement and rmse_improvement < min_improvement:
        return result

    old_path = Path(old_model_path)
    new_path = Path(new_model_path)
    backup_path = old_path.with_suffix(old_path.suffix + f".bak_{pd.Timestamp.utcnow().strftime('%Y%m%d%H%M%S')}")
    if old_path.exists():
        shutil.copy2(old_path, backup_path)
        result["backup_path"] = str(backup_path)
    shutil.copy2(new_path, old_path)
    result["activated"] = True
    result["reason"] = "new_model_improved"
    return result


def main() -> None:
    args = build_parser().parse_args()
    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    local_df = load_local_history(args.local_csv, args.local_load_col)
    influx_error = None
    influx_df = None
    if not args.skip_influx:
        try:
            influx_df = read_influx_load_history(args)
        except Exception as exc:
            influx_error = str(exc)
            if args.require_influx:
                raise

    load_df = clean_and_combine_load(local_df, influx_df, args)
    max_horizon = 96
    weather_start = pd.to_datetime(load_df["datetime_utc"], utc=True).min() - pd.Timedelta(hours=1)
    weather_end = pd.to_datetime(load_df["datetime_utc"], utc=True).max() + pd.Timedelta(minutes=15 * max_horizon)
    weather_df, weather_meta = fetch_meteostat_weather(weather_start, weather_end, args)

    frame_24h, feature_cols_24h, target_cols_24h, minutes_24h = build_supervised_frame(
        load_df=load_df,
        weather_df=weather_df,
        history=args.history,
        horizon=96,
    )
    if args.max_training_rows and args.max_training_rows > 0:
        frame_24h = frame_24h.tail(args.max_training_rows).reset_index(drop=True)

    frame_1h = frame_24h.copy()
    minutes_1h = minutes_24h[:4]
    feature_cols_1h = (
        ["load_kw"]
        + [f"load_lag_{idx}" for idx in range(1, args.history + 1)]
        + ["hour_sin", "hour_cos", "dow_sin", "dow_cos", "month_sin", "month_cos"]
        + [f"{col}_t+{minute}" for minute in minutes_1h for col in WEATHER_COLS]
    )
    target_cols_1h = [f"y_t+{minute}" for minute in minutes_1h]
    frame_1h = frame_1h.dropna(subset=feature_cols_1h + target_cols_1h).reset_index(drop=True)

    train_1h, valid_1h = split_train_validation(frame_1h, args.validation_fraction)
    train_24h, valid_24h = split_train_validation(frame_24h, args.validation_fraction)

    model_1h = fit_model(train_1h, feature_cols_1h, target_cols_1h, args, args.n_estimators_1h)
    model_24h = fit_model(train_24h, feature_cols_24h, target_cols_24h, args, args.n_estimators_24h)

    source_meta = {
        "local_csv": str(Path(args.local_csv)),
        "local_rows": int(len(local_df)),
        "influx_rows": int(len(influx_df)) if influx_df is not None else 0,
        "influx_error": influx_error,
        "combined_rows": int(len(load_df)),
        "weather": weather_meta,
    }
    save_model_bundle(args.model_1h_output, model_1h, args.history, 4, feature_cols_1h, minutes_1h, source_meta)
    save_model_bundle(args.model_24h_output, model_24h, args.history, 96, feature_cols_24h, minutes_24h, source_meta)

    new_1h_metrics = evaluate_model(model_1h, valid_1h, feature_cols_1h, target_cols_1h)
    new_24h_detailed = evaluate_model_detailed(model_24h, valid_24h, feature_cols_24h, target_cols_24h, minutes_24h)
    model_24h_metrics = new_24h_detailed["overall"]
    old_1h_metrics = evaluate_old_model(args.old_model_path, valid_1h, target_cols_1h)
    old_24h_detailed = evaluate_old_model_detailed(
        args.old_model_24h_path,
        valid_24h,
        target_cols_24h,
        minutes_24h,
    )
    activation = maybe_activate_model(
        old_model_path=args.old_model_path,
        new_model_path=args.model_1h_output,
        old_metrics=old_1h_metrics,
        new_metrics=new_1h_metrics,
        min_improvement=float(args.activation_improvement),
        activate=not args.no_activate,
    )

    report = {
        "created_at_utc": pd.Timestamp.utcnow().isoformat(),
        "feature_version": FEATURE_VERSION,
        "source_meta": source_meta,
        "rows": {
            "frame_1h": int(len(frame_1h)),
            "train_1h": int(len(train_1h)),
            "valid_1h": int(len(valid_1h)),
            "frame_24h": int(len(frame_24h)),
            "train_24h": int(len(train_24h)),
            "valid_24h": int(len(valid_24h)),
        },
        "metrics": {
            "old_1h": old_1h_metrics,
            "new_1h": new_1h_metrics,
            "old_24h": old_24h_detailed.get("overall") if isinstance(old_24h_detailed, dict) else None,
            "new_24h": new_24h_detailed["overall"],
            "model_24h": model_24h_metrics,
            "old_24h_horizon": old_24h_detailed.get("by_horizon") if isinstance(old_24h_detailed, dict) else None,
            "new_24h_horizon": new_24h_detailed["by_horizon"],
            "old_24h_error": old_24h_detailed.get("error") if isinstance(old_24h_detailed, dict) else None,
        },
        "activation": activation,
        "outputs": {
            "model_1h": str(Path(args.model_1h_output)),
            "model_24h": str(Path(args.model_24h_output)),
            "report": str(Path(args.report_output)),
        },
    }
    report_path = Path(args.report_output)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
