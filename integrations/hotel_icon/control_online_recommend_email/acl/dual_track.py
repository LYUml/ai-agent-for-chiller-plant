from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd


def _selected_window_records(selected_windows: pd.DataFrame) -> list[dict[str, Any]]:
    if selected_windows.empty:
        return []
    keep = [
        col
        for col in [
            "window_label",
            "start_utc",
            "end_utc",
            "total_drift_score",
            "operation_drift_score",
            "prediction_error_score",
            "control_relevance_score",
            "selection_reason",
        ]
        if col in selected_windows.columns
    ]
    return selected_windows[keep].to_dict(orient="records")


def _track(
    *,
    track_id: str,
    source_mode: str,
    runtime_dir: str | Path,
    obsidian_dir: str | Path | None,
    selected_windows: pd.DataFrame,
) -> dict[str, Any]:
    runtime = Path(runtime_dir)
    selected_path = runtime / "selected_windows.csv"
    common_manifest = {
        "selected_windows": str(selected_path),
        "human_validation_queue": str(runtime / "human_validation_queue.csv"),
        "replay_memory_manifest": str(runtime / "replay_memory_manifest.csv"),
        "model_activation_decision": str(runtime / "model_activation_decision.json"),
        "obsidian_dir": str(obsidian_dir) if obsidian_dir else None,
        "selected_window_records": _selected_window_records(selected_windows),
    }
    activation_policy = {
        "live_model_replacement": "disabled_by_default",
        "requires_human_approval": True,
        "minimum_recent_mape_improvement_pct": 5.0,
        "maximum_replay_memory_degradation_pct": 2.0,
        "rollback_required": True,
    }

    if track_id == "H-ACL":
        return {
            "track_id": "H-ACL",
            "track_name": "Historical-Hindcast ACL Candidate",
            "source_mode": source_mode,
            "purpose": "Long-window method validation using historical backfill and rolling hindcast evidence.",
            "shadow_scoring_frequency": "per_experiment_or_after_historical_data_refresh",
            "update_frequency": "monthly_or_per_experiment",
            "emergency_update_trigger": "not_applicable_for_offline_hindcast",
            "training_command": (
                "python3 control_online_recommend_email/acl/historical_backfill.py "
                "--window-hours 24 --top-k 10 --output-dir control_online_recommend_email/runtime/acl/historical"
            ),
            "data_manifest": {
                **common_manifest,
                "historical_forecast_error": str(runtime / "historical" / "historical_forecast_error.csv"),
                "historical_daily_drift_report": str(runtime / "historical" / "historical_daily_drift_report.csv"),
                "candidate_model_report": str(runtime / "historical" / "h_acl_candidate_model_report.json"),
            },
            "activation_policy": activation_policy,
            "preserve_intermediate_outputs": True,
        }

    return {
        "track_id": "O-ACL",
        "track_name": "Online-Weather Shadow ACL Candidate",
        "source_mode": source_mode,
        "purpose": "Deployment validation using online saved forecasts, weather inputs, and realized load.",
        "shadow_scoring_frequency": "hourly_or_daily",
        "update_frequency": "weekly_candidate_training",
        "emergency_update_trigger": "two_consecutive_days_high_drift_or_mape_degradation",
        "training_command": (
            "python3 control_online_recommend_email/acl/online_candidate_update.py "
            "--lookback-days 14 --output-dir control_online_recommend_email/runtime/acl/online"
        ),
        "data_manifest": {
            **common_manifest,
            "recommendation_history": "control_online_recommend_email/runtime/recommendation_history.jsonl",
            "load_forecast_24h_history": "control_online_recommend_email/runtime/load_forecast_24h_history.jsonl",
            "candidate_vs_live_forecast": str(runtime / "online" / "candidate_vs_live_forecast.csv"),
            "candidate_model_report": str(runtime / "online" / "o_acl_candidate_model_report.json"),
        },
        "activation_policy": activation_policy,
        "preserve_intermediate_outputs": True,
    }


def build_dual_track_update_plan(
    selected_windows: pd.DataFrame,
    runtime_dir: str | Path,
    obsidian_dir: str | Path | None = None,
) -> dict[str, Any]:
    return {
        "version": "dual_track_acl_v1",
        "live_model_replacement": "disabled",
        "recommended_online_model_update_frequency": "weekly_candidate_training",
        "recommended_online_scoring_frequency": "hourly_or_daily",
        "tracks": [
            _track(
                track_id="H-ACL",
                source_mode="historical_hindcast_backfill",
                runtime_dir=runtime_dir,
                obsidian_dir=obsidian_dir,
                selected_windows=selected_windows,
            ),
            _track(
                track_id="O-ACL",
                source_mode="online_weather_shadow",
                runtime_dir=runtime_dir,
                obsidian_dir=obsidian_dir,
                selected_windows=selected_windows,
            ),
        ],
    }
