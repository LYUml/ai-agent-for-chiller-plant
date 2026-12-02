from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control_online_recommend_email import train_load_models as training  # noqa: E402
from control_online_recommend_email.acl import influx_load_cache  # noqa: E402


CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = CURRENT_DIR / "runtime" / "acl" / "all_history"


def output_paths(output_dir: str | Path) -> dict[str, Path]:
    root = Path(output_dir)
    return {
        "model": root / "All_History_ACL_XGB_24h_96pts_candidate.pkl",
        "report": root / "all_history_training_report.json",
        "manifest": root / "all_history_data_manifest.csv",
    }


def filter_before_cutoff(frame: pd.DataFrame, cutoff_utc: Any) -> pd.DataFrame:
    work = frame.copy()
    work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, errors="coerce")
    cutoff = pd.to_datetime(cutoff_utc, utc=True, errors="raise")
    return work[work["datetime_utc"].notna() & work["datetime_utc"].le(cutoff)].sort_values("datetime_utc").reset_index(drop=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train an all-history 24h shadow candidate with an explicit cutoff.")
    parser.add_argument("--cutoff-utc", required=True)
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--local-csv", default=str(training.DEFAULT_LOCAL_CSV))
    parser.add_argument("--local-load-col", default=training.DEFAULT_LOAD_COL)
    parser.add_argument("--influx-days", type=int, default=3650)
    parser.add_argument("--skip-influx", action="store_true")
    parser.add_argument("--require-influx", action="store_true")
    parser.add_argument("--use-influx-cache", action="store_true")
    parser.add_argument("--refresh-influx-cache", action="store_true")
    parser.add_argument("--influx-cache-dir", default=str(influx_load_cache.DEFAULT_CACHE_DIR))
    parser.add_argument("--chunk-days", type=int, default=7)
    parser.add_argument("--influx-timeout-s", type=int, default=60)
    parser.add_argument("--validation-fraction", type=float, default=0.2)
    parser.add_argument("--history", type=int, default=24)
    parser.add_argument("--n-estimators", type=int, default=300)
    return parser


def _training_args(args: argparse.Namespace) -> argparse.Namespace:
    base = training.build_parser().parse_args([])
    base.local_csv = str(args.local_csv)
    base.local_load_col = str(args.local_load_col)
    base.influx_days = int(args.influx_days)
    base.skip_influx = bool(args.skip_influx)
    base.require_influx = bool(args.require_influx)
    base.validation_fraction = float(args.validation_fraction)
    base.history = int(args.history)
    base.n_estimators_24h = int(args.n_estimators)
    base.no_activate = True
    return base


def _cache_start_utc(local: pd.DataFrame, cutoff_utc: Any, train_args: argparse.Namespace) -> pd.Timestamp:
    cutoff = pd.to_datetime(cutoff_utc, utc=True)
    days_start = cutoff - pd.Timedelta(days=int(train_args.influx_days))
    if local.empty or "datetime_utc" not in local.columns:
        return days_start
    local_times = pd.to_datetime(local["datetime_utc"], utc=True, errors="coerce").dropna()
    if local_times.empty:
        return days_start
    overlap_start = local_times.max() - pd.Timedelta(days=1)
    return max(days_start, overlap_start)


def build_all_history_load_frame(
    local: pd.DataFrame,
    influx: pd.DataFrame | None,
    args: argparse.Namespace,
    train_args: argparse.Namespace,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    cache_meta: dict[str, Any] = {
        "enabled": bool(getattr(args, "use_influx_cache", False)),
        "refresh": bool(getattr(args, "refresh_influx_cache", False)),
    }
    if not bool(getattr(args, "use_influx_cache", False)):
        combined = training.clean_and_combine_load(local, influx, train_args)
        return filter_before_cutoff(combined, args.cutoff_utc), cache_meta

    cache_dir = Path(args.influx_cache_dir)
    start_utc = _cache_start_utc(local, args.cutoff_utc, train_args)
    end_utc = pd.to_datetime(args.cutoff_utc, utc=True)
    cache_meta.update(
        {
            "cache_dir": str(cache_dir),
            "cache_start_utc": start_utc.isoformat(),
            "cache_end_utc": end_utc.isoformat(),
            "chunk_days": int(args.chunk_days),
        }
    )
    if bool(getattr(args, "refresh_influx_cache", False)) and not train_args.skip_influx:
        cache_meta["refresh_result"] = influx_load_cache.refresh_influx_load_cache(
            start_utc=start_utc,
            end_utc=end_utc,
            cache_dir=cache_dir,
            chunk_days=int(args.chunk_days),
            timeout_s=int(args.influx_timeout_s),
            influx_url=train_args.influx_url,
            influx_org=train_args.influx_org,
            influx_bucket=train_args.influx_bucket,
            influx_token=train_args.influx_token,
            influx_measurement=train_args.influx_measurement,
            primary_load_point=train_args.primary_load_point,
            backup_load_point=train_args.backup_load_point,
        )
    cached = influx_load_cache.load_cached_influx_history(cache_dir, start_utc=start_utc, end_utc=end_utc)
    cache_meta["cache_rows"] = int(len(cached))
    if train_args.require_influx and cached.empty:
        raise RuntimeError(f"No cached Influx load rows available in {cache_dir}")
    combined = training.clean_and_combine_load(local, cached if not cached.empty else None, train_args)
    return filter_before_cutoff(combined, args.cutoff_utc), cache_meta


def train_all_history_candidate(args: argparse.Namespace) -> dict[str, Any]:
    train_args = _training_args(args)
    paths = output_paths(args.output_dir)
    paths["model"].parent.mkdir(parents=True, exist_ok=True)

    local = training.load_local_history(train_args.local_csv, train_args.local_load_col)
    influx = None
    influx_error = None
    if not train_args.skip_influx and not bool(getattr(args, "use_influx_cache", False)):
        try:
            influx = training.read_influx_load_history(train_args)
        except Exception as exc:
            influx_error = str(exc)
            if train_args.require_influx:
                raise

    combined, cache_meta = build_all_history_load_frame(local, influx, args, train_args)
    if combined.empty:
        raise RuntimeError("No all-history load rows remain before cutoff")

    weather_start = combined["datetime_utc"].min() - pd.Timedelta(hours=1)
    weather_end = combined["datetime_utc"].max() + pd.Timedelta(hours=24)
    weather, weather_meta = training.fetch_meteostat_weather(weather_start, weather_end, train_args)
    frame, feature_cols, target_cols, minutes = training.build_supervised_frame(
        combined, weather, history=train_args.history, horizon=96
    )
    train_df, valid_df = training.split_train_validation(frame, train_args.validation_fraction)
    model = training.fit_model(train_df, feature_cols, target_cols, train_args, train_args.n_estimators_24h)
    metrics = training.evaluate_model_detailed(model, valid_df, feature_cols, target_cols, minutes)
    source_meta = {
        "mode": "all_history_before_cutoff",
        "cutoff_utc": pd.to_datetime(args.cutoff_utc, utc=True).isoformat(),
        "local_rows": int(len(local)),
        "influx_rows": int(cache_meta.get("cache_rows", 0)) if cache_meta.get("enabled") else int(len(influx)) if influx is not None else 0,
        "influx_error": influx_error,
        "influx_cache": cache_meta,
        "combined_rows_before_cutoff": int(len(combined)),
        "weather": weather_meta,
    }
    training.save_model_bundle(paths["model"], model, train_args.history, 96, feature_cols, minutes, source_meta)

    manifest = combined[["datetime_utc", "load_kw", "source"]].copy()
    manifest["cutoff_utc"] = source_meta["cutoff_utc"]
    manifest.to_csv(paths["manifest"], index=False)
    report = {
        "status": "candidate_trained_shadow_only",
        "activation": {"activated": False, "reason": "shadow_only_no_activation"},
        "cutoff_utc": source_meta["cutoff_utc"],
        "data": {
            "first_datetime_utc": combined["datetime_utc"].min().isoformat(),
            "last_datetime_utc": combined["datetime_utc"].max().isoformat(),
            "combined_rows": int(len(combined)),
            "supervised_rows": int(len(frame)),
            "train_rows": int(len(train_df)),
            "validation_rows": int(len(valid_df)),
        },
        "metrics": metrics,
        "source_meta": source_meta,
        "outputs": {key: str(value) for key, value in paths.items()},
    }
    paths["report"].write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return report


def main() -> None:
    args = build_parser().parse_args()
    print(json.dumps(train_all_history_candidate(args), sort_keys=True, default=str))


if __name__ == "__main__":
    main()
