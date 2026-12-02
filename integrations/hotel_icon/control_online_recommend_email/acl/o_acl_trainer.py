from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control_online_recommend_email.acl.online_candidate_update import (  # noqa: E402
    build_online_candidate_update,
    expand_training_windows,
)


CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ACL_RUNTIME = CURRENT_DIR / "runtime" / "acl"
DEFAULT_SELECTED_WINDOWS = DEFAULT_ACL_RUNTIME / "selected_windows.csv"
DEFAULT_ONLINE_DIR = DEFAULT_ACL_RUNTIME / "online"
DEFAULT_COOLING_LOAD_HISTORY = DEFAULT_ONLINE_DIR / "o_acl_15min_cooling_load_history.csv"
DEFAULT_RECOMMENDATION_HISTORY = CURRENT_DIR / "runtime" / "recommendation_history.jsonl"
DEFAULT_OLD_24H_MODEL = CURRENT_DIR / "models" / "XGB_24h_96pts_Load_Forecast_HK.pkl"
DEFAULT_CANDIDATE_MODEL = DEFAULT_ONLINE_DIR / "O_ACL_XGB_24h_96pts_candidate.pkl"
DEFAULT_CANDIDATE_REPORT = DEFAULT_ONLINE_DIR / "o_acl_candidate_model_report.json"
DEFAULT_CANDIDATE_VS_LIVE = DEFAULT_ONLINE_DIR / "candidate_vs_live_forecast.csv"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, sort_keys=True, default=str)
        handle.write("\n")


def _read_selected_windows(path: str | Path) -> pd.DataFrame:
    selected_path = Path(path)
    if not selected_path.exists():
        return pd.DataFrame(columns=["window_label", "start_utc", "end_utc", "selected_for_update"])
    selected = pd.read_csv(selected_path)
    if "selected_for_update" in selected.columns:
        selected = selected[selected["selected_for_update"].astype(str).str.lower().isin(["true", "1", "yes"])]
    return selected.reset_index(drop=True)


def _read_cooling_load_history(path: str | Path) -> pd.DataFrame:
    csv_path = Path(path)
    if not csv_path.exists():
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    df = pd.read_csv(csv_path)
    if "datetime_utc" not in df.columns or "load_kw" not in df.columns:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    out = pd.DataFrame(
        {
            "datetime_utc": pd.to_datetime(df["datetime_utc"], utc=True, errors="coerce"),
            "load_kw": pd.to_numeric(df["load_kw"], errors="coerce"),
            "load_source": df.get("load_source", pd.Series(["unknown"] * len(df))).fillna("unknown"),
            "quality_flag": df.get("quality_flag", pd.Series(["ok"] * len(df))).fillna("ok"),
        }
    )
    out = out[out["quality_flag"].astype(str).eq("ok")]
    return (
        out.dropna(subset=["datetime_utc", "load_kw"])
        .sort_values("datetime_utc")
        .drop_duplicates("datetime_utc")
        .reset_index(drop=True)
    )


def build_o_acl_training_load_frame(
    *,
    selected_windows_path: str | Path = DEFAULT_SELECTED_WINDOWS,
    cooling_load_history_path: str | Path = DEFAULT_COOLING_LOAD_HISTORY,
    history_hours: int = 6,
    horizon_hours: int = 24,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    selected = _read_selected_windows(selected_windows_path)
    expanded = expand_training_windows(selected, history_hours=history_hours, horizon_hours=horizon_hours)
    history = _read_cooling_load_history(cooling_load_history_path)
    if expanded.empty or history.empty:
        return history.iloc[0:0].copy(), []

    mask = pd.Series(False, index=history.index)
    intervals: list[dict[str, Any]] = []
    for _, row in expanded.iterrows():
        start = pd.to_datetime(row["required_start_utc"], utc=True)
        end = pd.to_datetime(row["required_end_utc"], utc=True)
        mask = mask | ((history["datetime_utc"] >= start) & (history["datetime_utc"] <= end))
        intervals.append(row.to_dict())

    filtered = history.loc[mask, ["datetime_utc", "load_kw", "load_source"]].copy()
    return filtered.sort_values("datetime_utc").drop_duplicates("datetime_utc").reset_index(drop=True), intervals


def _metric_improvement(old_metrics: dict[str, float] | None, new_metrics: dict[str, float] | None) -> dict[str, Any]:
    if not old_metrics or not new_metrics:
        return {"status": "metrics_unavailable"}
    out: dict[str, Any] = {}
    for key in ["mae_kw", "rmse_kw", "bias_kw"]:
        old = old_metrics.get(key)
        new = new_metrics.get(key)
        if old is None or new is None:
            continue
        out[f"{key}_old"] = float(old)
        out[f"{key}_new"] = float(new)
        out[f"{key}_delta"] = float(new - old)
        if key != "bias_kw" and old:
            out[f"{key}_improvement_pct"] = float((old - new) / old * 100.0)
    return out


def _build_candidate_vs_live_frame(
    valid_df: pd.DataFrame,
    feature_cols: list[str],
    target_cols: list[str],
    old_pred: np.ndarray | None,
    new_pred: np.ndarray,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    y_true = valid_df[target_cols].to_numpy(dtype=float)
    times = pd.to_datetime(valid_df["datetime_utc"], utc=True, errors="coerce")
    horizon = min(y_true.shape[1], new_pred.shape[1], len(target_cols))
    if old_pred is not None:
        horizon = min(horizon, old_pred.shape[1])
    for row_idx in range(len(valid_df)):
        for horizon_idx in range(horizon):
            minute = int(target_cols[horizon_idx].split("+")[1])
            base: dict[str, Any] = {
                "issue_time_utc": times.iloc[row_idx].isoformat(),
                "target_time_utc": (times.iloc[row_idx] + pd.Timedelta(minutes=minute)).isoformat(),
                "horizon_min": minute,
                "actual_kw": float(y_true[row_idx, horizon_idx]),
                "candidate_kw": float(new_pred[row_idx, horizon_idx]),
                "candidate_abs_error_kw": abs(float(new_pred[row_idx, horizon_idx] - y_true[row_idx, horizon_idx])),
            }
            if old_pred is not None:
                base["live_kw"] = float(old_pred[row_idx, horizon_idx])
                base["live_abs_error_kw"] = abs(float(old_pred[row_idx, horizon_idx] - y_true[row_idx, horizon_idx]))
            rows.append(base)
    return pd.DataFrame(rows)


def _train_candidate_model(
    *,
    load_frame: pd.DataFrame,
    output_dir: Path,
    candidate_model_path: Path,
    old_24h_model_path: Path,
    history: int,
    validation_fraction: float,
    n_estimators_24h: int,
    random_state: int,
) -> dict[str, Any]:
    sys.path.insert(0, str(CURRENT_DIR))
    import train_load_models as tlm

    args = argparse.Namespace(
        weather_lat=22.3009,
        weather_lon=114.1773,
        weather_alt=10.0,
        weather_station_limit=8,
        default_weather_temp_c=28.0,
        default_weather_rhum=80.0,
        learning_rate=0.05,
        max_depth=6,
        subsample=0.8,
        colsample_bytree=0.8,
        random_state=int(random_state),
        n_estimators_24h=int(n_estimators_24h),
    )
    weather_start = pd.to_datetime(load_frame["datetime_utc"], utc=True).min() - pd.Timedelta(hours=1)
    weather_end = pd.to_datetime(load_frame["datetime_utc"], utc=True).max() + pd.Timedelta(hours=24)
    weather_df, weather_meta = tlm.fetch_meteostat_weather(weather_start, weather_end, args)
    frame_24h, feature_cols, target_cols, minutes = tlm.build_supervised_frame(
        load_df=load_frame[["datetime_utc", "load_kw"]].copy(),
        weather_df=weather_df,
        history=int(history),
        horizon=96,
    )
    train_df, valid_df = tlm.split_train_validation(frame_24h, validation_fraction)
    model = tlm.fit_model(train_df, feature_cols, target_cols, args, n_estimators_24h)
    source_meta = {
        "source_mode": "online_selected_windows",
        "load_history_rows": int(len(load_frame)),
        "supervised_rows": int(len(frame_24h)),
        "weather": weather_meta,
    }
    tlm.save_model_bundle(candidate_model_path, model, history, 96, feature_cols, minutes, source_meta)
    new_detailed = tlm.evaluate_model_detailed(model, valid_df, feature_cols, target_cols, minutes)
    old_detailed = tlm.evaluate_old_model_detailed(old_24h_model_path, valid_df, target_cols, minutes)

    new_pred = np.asarray(model.predict(valid_df[feature_cols].to_numpy(dtype=float)), dtype=float)
    new_pred = np.maximum(new_pred, 0.0)
    old_pred = tlm.predict_old_model(old_24h_model_path, valid_df, len(target_cols)) if Path(old_24h_model_path).exists() else None
    compare = _build_candidate_vs_live_frame(valid_df, feature_cols, target_cols, old_pred, new_pred)
    compare_path = output_dir / "candidate_vs_live_forecast.csv"
    compare.to_csv(compare_path, index=False)

    old_overall = old_detailed.get("overall") if isinstance(old_detailed, dict) else None
    return {
        "frame_24h": int(len(frame_24h)),
        "train_24h": int(len(train_df)),
        "valid_24h": int(len(valid_df)),
        "metrics": {
            "old_24h": old_overall,
            "new_24h": new_detailed["overall"],
            "old_24h_horizon": old_detailed.get("by_horizon") if isinstance(old_detailed, dict) else None,
            "new_24h_horizon": new_detailed["by_horizon"],
            "improvement": _metric_improvement(old_overall, new_detailed["overall"]),
        },
        "candidate_vs_live_rows": int(len(compare)),
        "candidate_vs_live_forecast": str(compare_path),
    }


def run_o_acl_candidate_training(
    *,
    selected_windows_path: str | Path = DEFAULT_SELECTED_WINDOWS,
    cooling_load_history_path: str | Path = DEFAULT_COOLING_LOAD_HISTORY,
    recommendation_history_path: str | Path = DEFAULT_RECOMMENDATION_HISTORY,
    output_dir: str | Path = DEFAULT_ONLINE_DIR,
    old_24h_model_path: str | Path = DEFAULT_OLD_24H_MODEL,
    candidate_model_path: str | Path = DEFAULT_CANDIDATE_MODEL,
    train_model: bool = True,
    as_of_utc: pd.Timestamp | None = None,
    min_supervised_rows: int = 20,
    history: int = 24,
    validation_fraction: float = 0.2,
    n_estimators_24h: int = 120,
    random_state: int = 42,
) -> dict[str, Any]:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate_model = Path(candidate_model_path)
    if not candidate_model.is_absolute():
        candidate_model = out_dir / candidate_model.name

    readiness = build_online_candidate_update(
        selected_windows_path=selected_windows_path,
        recommendation_history_path=recommendation_history_path,
        output_dir=out_dir,
        cooling_load_history_path=cooling_load_history_path,
        as_of_utc=as_of_utc,
    )
    load_frame, intervals = build_o_acl_training_load_frame(
        selected_windows_path=selected_windows_path,
        cooling_load_history_path=cooling_load_history_path,
        history_hours=6,
        horizon_hours=24,
    )
    result: dict[str, Any] = {
        "status": readiness["status"],
        "candidate_training_ran": False,
        "blocked_reasons": list(readiness.get("blocked_reasons", [])),
        "selected_windows_path": str(selected_windows_path),
        "cooling_load_history_path": str(cooling_load_history_path),
        "training_intervals": intervals,
        "training_rows": {
            "load_history_rows": int(len(load_frame)),
        },
        "activation": {"activated": False, "reason": "shadow_only_no_activation"},
        "outputs": {
            "candidate_model": str(candidate_model),
            "candidate_report": str(out_dir / "o_acl_candidate_model_report.json"),
            "candidate_vs_live_forecast": str(out_dir / "candidate_vs_live_forecast.csv"),
        },
    }

    if readiness["status"] != "ready_for_candidate_training":
        _write_json(out_dir / "o_acl_candidate_model_report.json", result)
        return result

    if not train_model:
        _write_json(out_dir / "o_acl_candidate_model_report.json", result)
        return result

    train_result = _train_candidate_model(
        load_frame=load_frame,
        output_dir=out_dir,
        candidate_model_path=candidate_model,
        old_24h_model_path=Path(old_24h_model_path),
        history=int(history),
        validation_fraction=float(validation_fraction),
        n_estimators_24h=int(n_estimators_24h),
        random_state=int(random_state),
    )
    result["training_rows"].update(
        {
            "frame_24h": train_result["frame_24h"],
            "train_24h": train_result["train_24h"],
            "valid_24h": train_result["valid_24h"],
        }
    )
    if train_result["frame_24h"] < int(min_supervised_rows):
        result["status"] = "pending_or_blocked"
        result["blocked_reasons"].append("insufficient_supervised_rows")
    else:
        result["candidate_training_ran"] = True
        result["status"] = "candidate_trained_shadow_only"
    result["metrics"] = train_result["metrics"]
    result["candidate_vs_live_rows"] = train_result["candidate_vs_live_rows"]
    _write_json(out_dir / "o_acl_candidate_model_report.json", result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train O-ACL selected-window 24h candidate in shadow mode.")
    parser.add_argument("--selected-windows", default=str(DEFAULT_SELECTED_WINDOWS))
    parser.add_argument("--cooling-load-history", default=str(DEFAULT_COOLING_LOAD_HISTORY))
    parser.add_argument("--recommendation-history", default=str(DEFAULT_RECOMMENDATION_HISTORY))
    parser.add_argument("--output-dir", default=str(DEFAULT_ONLINE_DIR))
    parser.add_argument("--old-24h-model-path", default=str(DEFAULT_OLD_24H_MODEL))
    parser.add_argument("--candidate-model-path", default=str(DEFAULT_CANDIDATE_MODEL))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--n-estimators-24h", type=int, default=120)
    parser.add_argument("--min-supervised-rows", type=int, default=20)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    result = run_o_acl_candidate_training(
        selected_windows_path=args.selected_windows,
        cooling_load_history_path=args.cooling_load_history,
        recommendation_history_path=args.recommendation_history,
        output_dir=args.output_dir,
        old_24h_model_path=args.old_24h_model_path,
        candidate_model_path=args.candidate_model_path,
        train_model=not args.dry_run,
        n_estimators_24h=args.n_estimators_24h,
        min_supervised_rows=args.min_supervised_rows,
    )
    print(json.dumps(result, ensure_ascii=True, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
