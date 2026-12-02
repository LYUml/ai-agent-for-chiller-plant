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

from control_online_recommend_email.acl.o_acl_trainer import (  # noqa: E402
    build_o_acl_training_load_frame,
)


CURRENT_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = CURRENT_DIR.parent
DEFAULT_ACL_RUNTIME = CURRENT_DIR / "runtime" / "acl"
DEFAULT_SELECTED_WINDOWS = DEFAULT_ACL_RUNTIME / "selected_windows.csv"
DEFAULT_ONLINE_DIR = DEFAULT_ACL_RUNTIME / "online"
DEFAULT_HYBRID_DIR = DEFAULT_ACL_RUNTIME / "hybrid"
DEFAULT_COOLING_LOAD_HISTORY = DEFAULT_ONLINE_DIR / "o_acl_15min_cooling_load_history.csv"
DEFAULT_OLD_24H_MODEL = CURRENT_DIR / "models" / "XGB_24h_96pts_Load_Forecast_HK.pkl"
DEFAULT_CANDIDATE_MODEL = DEFAULT_HYBRID_DIR / "Hybrid_ACL_XGB_24h_96pts_candidate.pkl"
DEFAULT_REPORT = DEFAULT_HYBRID_DIR / "hybrid_acl_candidate_model_report.json"
DEFAULT_MANIFEST = DEFAULT_HYBRID_DIR / "hybrid_acl_training_manifest.csv"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, sort_keys=True, default=str)
        handle.write("\n")


def compute_active_sample_weight(
    *,
    base_weight_sum: float,
    replay_weight_sum: float,
    active_rows: int,
    target_share: float,
) -> float:
    rows = int(active_rows)
    target = min(max(float(target_share), 0.0), 0.9)
    existing_weight = max(float(base_weight_sum), 0.0) + max(float(replay_weight_sum), 0.0)
    if rows <= 0 or target <= 0.0 or existing_weight <= 0.0:
        return 1.0
    return float(target * existing_weight / (rows * (1.0 - target)))


def mark_representative_replay_rows(frame: pd.DataFrame, max_rows: int = 128) -> pd.DataFrame:
    out = frame.copy().reset_index(drop=True)
    out["sample_role"] = "base_history"
    out["is_replay_representative"] = False
    if out.empty or max_rows <= 0 or "datetime_utc" not in out.columns or "load_kw" not in out.columns:
        return out

    ts = pd.to_datetime(out["datetime_utc"], utc=True, errors="coerce")
    load = pd.to_numeric(out["load_kw"], errors="coerce")
    work = pd.DataFrame({"idx": out.index, "hour_block": (ts.dt.hour // 6).fillna(-1).astype(int), "load_kw": load})
    try:
        work["load_bin"] = pd.qcut(work["load_kw"].rank(method="first"), q=min(4, len(work)), labels=False, duplicates="drop")
    except ValueError:
        work["load_bin"] = 0
    work = work.dropna(subset=["load_kw", "load_bin"])
    chosen: list[int] = []
    for _, group in work.groupby(["hour_block", "load_bin"], sort=True):
        if len(chosen) >= int(max_rows):
            break
        median_load = group["load_kw"].median()
        nearest_idx = (group["load_kw"] - median_load).abs().sort_values().index[0]
        chosen.append(int(group.loc[nearest_idx, "idx"]))

    if len(chosen) < min(int(max_rows), len(out)):
        remaining = [int(idx) for idx in out.index if int(idx) not in set(chosen)]
        needed = min(int(max_rows), len(out)) - len(chosen)
        if needed > 0 and remaining:
            positions = np.linspace(0, len(remaining) - 1, num=min(needed, len(remaining)), dtype=int)
            chosen.extend(int(remaining[pos]) for pos in positions)

    out.loc[chosen[: int(max_rows)], "is_replay_representative"] = True
    out.loc[out["is_replay_representative"], "sample_role"] = "representative_replay"
    return out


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


def _training_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        local_csv=str(args.local_csv),
        local_load_col=str(args.local_load_col),
        history=int(args.history),
        freq="15min",
        validation_fraction=float(args.validation_fraction),
        min_load_kw=float(args.min_load_kw),
        max_load_kw=float(args.max_load_kw),
        skip_influx=False,
        require_influx=bool(args.require_influx),
        influx_url=str(args.influx_url),
        influx_org=str(args.influx_org),
        influx_bucket=str(args.influx_bucket),
        influx_token=str(args.influx_token),
        influx_measurement=str(args.influx_measurement),
        influx_days=int(args.influx_days),
        primary_load_point=str(args.primary_load_point),
        backup_load_point=str(args.backup_load_point),
        weather_lat=float(args.weather_lat),
        weather_lon=float(args.weather_lon),
        weather_alt=float(args.weather_alt),
        weather_station_limit=int(args.weather_station_limit),
        default_weather_temp_c=float(args.default_weather_temp_c),
        default_weather_rhum=float(args.default_weather_rhum),
        n_estimators_24h=int(args.n_estimators_24h),
        learning_rate=float(args.learning_rate),
        max_depth=int(args.max_depth),
        subsample=float(args.subsample),
        colsample_bytree=float(args.colsample_bytree),
        random_state=int(args.random_state),
    )


def _load_base_history(tlm: Any, args: argparse.Namespace) -> tuple[pd.DataFrame, dict[str, Any]]:
    local_path = Path(args.local_csv)
    if local_path.exists():
        local_df = tlm.load_local_history(local_path, args.local_load_col)
    else:
        local_df = pd.DataFrame(columns=["datetime_utc", "load_kw", "source"])
    influx_error = None
    influx_df = None
    try:
        influx_df = tlm.read_influx_load_history(args)
    except Exception as exc:
        influx_error = str(exc)
        if args.require_influx:
            raise
    load_df = tlm.clean_and_combine_load(local_df, influx_df, args)
    return load_df, {
        "local_csv": str(local_path),
        "local_rows": int(len(local_df)),
        "influx_rows": int(len(influx_df)) if influx_df is not None else 0,
        "influx_error": influx_error,
        "combined_rows": int(len(load_df)),
    }


def _build_weather(tlm: Any, load_frames: list[pd.DataFrame], args: argparse.Namespace) -> tuple[pd.DataFrame, dict[str, Any]]:
    non_empty = [frame for frame in load_frames if frame is not None and not frame.empty]
    if not non_empty:
        return pd.DataFrame(columns=["datetime_utc", "temp", "rhum"]), {"weather_source": "none_no_load_rows"}
    starts = [pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce").min() for frame in non_empty]
    ends = [pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce").max() for frame in non_empty]
    start_utc = min(starts) - pd.Timedelta(hours=1)
    end_utc = max(ends) + pd.Timedelta(hours=24)
    return tlm.fetch_meteostat_weather(start_utc, end_utc, args)


def _empty_report(
    *,
    out_dir: Path,
    candidate_model: Path,
    selected_windows_path: str | Path,
    cooling_load_history_path: str | Path,
    active_target_share: float,
    status: str,
) -> dict[str, Any]:
    return {
        "created_at_utc": pd.Timestamp.utcnow().isoformat(),
        "status": status,
        "candidate_training_ran": False,
        "selected_windows_path": str(selected_windows_path),
        "cooling_load_history_path": str(cooling_load_history_path),
        "training_rows": {},
        "sample_weighting": {"active_target_share": float(active_target_share)},
        "activation": {"activated": False, "reason": "shadow_only_no_activation"},
        "outputs": {
            "candidate_model": str(candidate_model),
            "candidate_report": str(out_dir / "hybrid_acl_candidate_model_report.json"),
            "training_manifest": str(out_dir / "hybrid_acl_training_manifest.csv"),
        },
    }


def run_hybrid_acl_candidate_training(
    *,
    selected_windows_path: str | Path = DEFAULT_SELECTED_WINDOWS,
    cooling_load_history_path: str | Path = DEFAULT_COOLING_LOAD_HISTORY,
    output_dir: str | Path = DEFAULT_HYBRID_DIR,
    old_24h_model_path: str | Path = DEFAULT_OLD_24H_MODEL,
    candidate_model_path: str | Path = DEFAULT_CANDIDATE_MODEL,
    local_csv: str | Path | None = None,
    train_model: bool = True,
    base_frame: pd.DataFrame | None = None,
    weather_frame: pd.DataFrame | None = None,
    active_target_share: float = 0.25,
    replay_weight: float = 1.25,
    max_replay_rows: int = 256,
    min_supervised_rows: int = 50,
    history: int = 24,
    validation_fraction: float = 0.2,
    n_estimators_24h: int = 300,
    influx_days: int = 63,
    require_influx: bool = True,
) -> dict[str, Any]:
    sys.path.insert(0, str(CURRENT_DIR))
    import train_load_models as tlm

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate_model = Path(candidate_model_path)
    if not candidate_model.is_absolute():
        candidate_model = out_dir / candidate_model.name

    parser_defaults = tlm.build_parser().parse_args([])
    parser_defaults.local_csv = str(local_csv or (DEFAULT_ACL_RUNTIME / "historical" / "empty_local_history.csv"))
    parser_defaults.history = int(history)
    parser_defaults.validation_fraction = float(validation_fraction)
    parser_defaults.n_estimators_24h = int(n_estimators_24h)
    parser_defaults.influx_days = int(influx_days)
    parser_defaults.require_influx = bool(require_influx)
    args = _training_args(parser_defaults)

    active_load_frame, intervals = build_o_acl_training_load_frame(
        selected_windows_path=selected_windows_path,
        cooling_load_history_path=cooling_load_history_path,
        history_hours=6,
        horizon_hours=24,
    )

    report = _empty_report(
        out_dir=out_dir,
        candidate_model=candidate_model,
        selected_windows_path=selected_windows_path,
        cooling_load_history_path=cooling_load_history_path,
        active_target_share=active_target_share,
        status="dry_run_shadow_only" if not train_model else "pending_or_blocked",
    )
    report["training_intervals"] = intervals
    report["training_rows"]["active_load_rows"] = int(len(active_load_frame))

    if not train_model:
        _write_json(out_dir / "hybrid_acl_candidate_model_report.json", report)
        return report

    if base_frame is None:
        base_load_frame, source_meta = _load_base_history(tlm, args)
    else:
        base_load_frame = base_frame.copy()
        base_load_frame["datetime_utc"] = pd.to_datetime(base_load_frame["datetime_utc"], utc=True, errors="coerce")
        base_load_frame["load_kw"] = pd.to_numeric(base_load_frame["load_kw"], errors="coerce")
        source_meta = {"source_mode": "injected_base_frame", "combined_rows": int(len(base_load_frame))}

    if weather_frame is None:
        weather_df, weather_meta = _build_weather(tlm, [base_load_frame, active_load_frame], args)
    else:
        weather_df = weather_frame.copy()
        weather_df["datetime_utc"] = pd.to_datetime(weather_df["datetime_utc"], utc=True, errors="coerce")
        weather_meta = {"weather_source": "injected_weather_frame"}

    source_meta["weather"] = weather_meta

    frame_24h, feature_cols, target_cols, minutes = tlm.build_supervised_frame(
        load_df=base_load_frame[["datetime_utc", "load_kw"]].copy(),
        weather_df=weather_df,
        history=int(history),
        horizon=96,
    )
    if len(frame_24h) < int(min_supervised_rows):
        report["blocked_reasons"] = ["insufficient_base_supervised_rows"]
        report["training_rows"].update({"base_frame_24h": int(len(frame_24h))})
        _write_json(out_dir / "hybrid_acl_candidate_model_report.json", report)
        return report

    marked = mark_representative_replay_rows(frame_24h, max_rows=int(max_replay_rows))
    train_base, valid_base = tlm.split_train_validation(marked, float(validation_fraction))
    train_base = train_base.copy()
    train_base["sample_weight"] = np.where(
        train_base["is_replay_representative"].astype(bool),
        float(replay_weight),
        1.0,
    )

    active_supervised = pd.DataFrame(columns=frame_24h.columns)
    if not active_load_frame.empty:
        active_supervised, _, _, _ = tlm.build_supervised_frame(
            load_df=active_load_frame[["datetime_utc", "load_kw"]].copy(),
            weather_df=weather_df,
            history=int(history),
            horizon=96,
        )

    active_weight = compute_active_sample_weight(
        base_weight_sum=float((~train_base["is_replay_representative"].astype(bool)).sum()),
        replay_weight_sum=float(train_base.loc[train_base["is_replay_representative"].astype(bool), "sample_weight"].sum()),
        active_rows=int(len(active_supervised)),
        target_share=float(active_target_share),
    )
    if not active_supervised.empty:
        active_supervised = active_supervised.copy()
        active_supervised["sample_role"] = "active_window"
        active_supervised["is_replay_representative"] = False
        active_supervised["sample_weight"] = float(active_weight)

    train_df = pd.concat([train_base, active_supervised], ignore_index=True, sort=False)
    train_df = train_df.dropna(subset=feature_cols + target_cols).reset_index(drop=True)
    sample_weight = train_df["sample_weight"].to_numpy(dtype=float)

    model = tlm.fit_model(
        train_df,
        feature_cols,
        target_cols,
        args,
        int(n_estimators_24h),
        sample_weight=sample_weight,
    )
    tlm.save_model_bundle(candidate_model, model, int(history), 96, feature_cols, minutes, source_meta)

    new_base_detailed = tlm.evaluate_model_detailed(model, valid_base, feature_cols, target_cols, minutes)
    old_base_detailed = tlm.evaluate_old_model_detailed(Path(old_24h_model_path), valid_base, target_cols, minutes)
    active_detailed = None
    old_active_detailed = None
    if not active_supervised.empty:
        active_detailed = tlm.evaluate_model_detailed(model, active_supervised, feature_cols, target_cols, minutes)
        old_active_detailed = tlm.evaluate_old_model_detailed(Path(old_24h_model_path), active_supervised, target_cols, minutes)

    manifest_cols = ["datetime_utc", "sample_role", "sample_weight", "load_kw"]
    manifest = train_df[[col for col in manifest_cols if col in train_df.columns]].copy()
    manifest.to_csv(out_dir / "hybrid_acl_training_manifest.csv", index=False)

    old_base_overall = old_base_detailed.get("overall") if isinstance(old_base_detailed, dict) else None
    old_active_overall = old_active_detailed.get("overall") if isinstance(old_active_detailed, dict) else None
    active_weight_sum = float(active_supervised["sample_weight"].sum()) if not active_supervised.empty else 0.0
    total_weight_sum = float(sample_weight.sum()) if len(sample_weight) else 0.0
    report.update(
        {
            "created_at_utc": pd.Timestamp.utcnow().isoformat(),
            "status": "candidate_trained_shadow_only",
            "candidate_training_ran": True,
            "feature_version": tlm.FEATURE_VERSION,
            "source_meta": source_meta,
            "training_rows": {
                "base_load_rows": int(len(base_load_frame)),
                "active_load_rows": int(len(active_load_frame)),
                "base_frame_24h": int(len(frame_24h)),
                "base_train_24h": int(len(train_base)),
                "base_valid_24h": int(len(valid_base)),
                "active_frame_24h": int(len(active_supervised)),
                "hybrid_train_24h": int(len(train_df)),
                "representative_replay_rows": int(train_base["is_replay_representative"].sum()),
            },
            "sample_weighting": {
                "base_weight": 1.0,
                "replay_weight": float(replay_weight),
                "active_weight": float(active_weight),
                "active_target_share": float(active_target_share),
                "active_effective_share": float(active_weight_sum / total_weight_sum) if total_weight_sum else 0.0,
                "total_weight_sum": total_weight_sum,
            },
            "metrics": {
                "old_24h_base_validation": old_base_overall,
                "new_24h_base_validation": new_base_detailed["overall"],
                "base_validation_improvement": _metric_improvement(old_base_overall, new_base_detailed["overall"]),
                "old_24h_active_slice": old_active_overall,
                "new_24h_active_slice": active_detailed["overall"] if active_detailed else None,
                "active_slice_improvement": _metric_improvement(
                    old_active_overall,
                    active_detailed["overall"] if active_detailed else None,
                ),
                "old_24h_base_horizon": old_base_detailed.get("by_horizon") if isinstance(old_base_detailed, dict) else None,
                "new_24h_base_horizon": new_base_detailed["by_horizon"],
            },
            "activation": {"activated": False, "reason": "shadow_only_no_activation"},
            "outputs": {
                "candidate_model": str(candidate_model),
                "candidate_report": str(out_dir / "hybrid_acl_candidate_model_report.json"),
                "training_manifest": str(out_dir / "hybrid_acl_training_manifest.csv"),
            },
        }
    )
    _write_json(out_dir / "hybrid_acl_candidate_model_report.json", report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train Hybrid ACL weighted 24h candidate in shadow mode.")
    parser.add_argument("--selected-windows", default=str(DEFAULT_SELECTED_WINDOWS))
    parser.add_argument("--cooling-load-history", default=str(DEFAULT_COOLING_LOAD_HISTORY))
    parser.add_argument("--output-dir", default=str(DEFAULT_HYBRID_DIR))
    parser.add_argument("--old-24h-model-path", default=str(DEFAULT_OLD_24H_MODEL))
    parser.add_argument("--candidate-model-path", default=str(DEFAULT_CANDIDATE_MODEL))
    parser.add_argument("--local-csv", default=str(DEFAULT_ACL_RUNTIME / "historical" / "empty_local_history.csv"))
    parser.add_argument("--influx-days", type=int, default=63)
    parser.add_argument("--active-target-share", type=float, default=0.25)
    parser.add_argument("--replay-weight", type=float, default=1.25)
    parser.add_argument("--max-replay-rows", type=int, default=256)
    parser.add_argument("--n-estimators-24h", type=int, default=300)
    parser.add_argument("--min-supervised-rows", type=int, default=50)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    result = run_hybrid_acl_candidate_training(
        selected_windows_path=args.selected_windows,
        cooling_load_history_path=args.cooling_load_history,
        output_dir=args.output_dir,
        old_24h_model_path=args.old_24h_model_path,
        candidate_model_path=args.candidate_model_path,
        local_csv=args.local_csv,
        train_model=not args.dry_run,
        active_target_share=args.active_target_share,
        replay_weight=args.replay_weight,
        max_replay_rows=args.max_replay_rows,
        n_estimators_24h=args.n_estimators_24h,
        min_supervised_rows=args.min_supervised_rows,
    )
    print(json.dumps(result, ensure_ascii=True, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
