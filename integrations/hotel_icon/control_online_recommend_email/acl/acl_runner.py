from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from control_online_recommend_email.acl.drift import (
    build_forecast_error_frame,
    build_recommendation_frame,
    build_window_drift_report,
)
from control_online_recommend_email.acl.dual_track import build_dual_track_update_plan
from control_online_recommend_email.acl.obsidian import render_experiment_index, render_experiment_note
from control_online_recommend_email.acl.replay import build_replay_memory_manifest
from control_online_recommend_email.acl.selection import select_active_windows

CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_RUNTIME_DIR = CURRENT_DIR / "runtime" / "acl"
DEFAULT_RECOMMENDATION_HISTORY = CURRENT_DIR / "runtime" / "recommendation_history.jsonl"
DEFAULT_FORECAST_HISTORY = CURRENT_DIR / "runtime" / "load_forecast_24h_history.jsonl"
NOTE_TITLE = "2026-06-17 Hotel ICON ACL - Shadow Deployment MVP"


def _load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    jsonl_path = Path(path)
    if not jsonl_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=True, indent=2, sort_keys=True, default=str)
        handle.write("\n")


def _write_obsidian_files(obsidian_dir: Path, note: str, index: str) -> None:
    obsidian_dir.mkdir(parents=True, exist_ok=True)
    (obsidian_dir / f"{NOTE_TITLE}.md").write_text(note, encoding="utf-8")
    (obsidian_dir / "Hotel ICON ACL - Experiment Index.md").write_text(index, encoding="utf-8")


def run_shadow(
    recommendation_history: str | Path = DEFAULT_RECOMMENDATION_HISTORY,
    forecast_history: str | Path = DEFAULT_FORECAST_HISTORY,
    runtime_dir: str | Path = DEFAULT_RUNTIME_DIR,
    obsidian_dir: str | Path | None = None,
    top_k: int = 3,
    window_hours: int = 2,
    write_dual_track: bool = False,
) -> dict[str, Any]:
    runtime_path = Path(runtime_dir)
    runtime_path.mkdir(parents=True, exist_ok=True)

    recommendation_rows = _load_jsonl(recommendation_history)
    forecast_rows = _load_jsonl(forecast_history)
    rec_frame = build_recommendation_frame(recommendation_rows)
    error_frame = build_forecast_error_frame(forecast_rows, rec_frame)
    drift_report = build_window_drift_report(rec_frame, error_frame, window_hours=window_hours)
    selected = select_active_windows(drift_report, top_k=top_k)
    replay_manifest = build_replay_memory_manifest(selected)
    human_queue = selected.copy()
    if not human_queue.empty:
        human_queue["validation_task"] = "confirm control event, sensor quality, and update eligibility"

    decision = {
        "activation_decision": "shadow_only_no_activation",
        "reason": "V1 reports drift and candidate windows only; live model replacement is disabled.",
        "live_model_replaced": False,
        "selected_window_count": int(len(selected)),
        "max_total_drift_score": float(selected["total_drift_score"].max()) if not selected.empty else 0.0,
        "recommendation_history": str(recommendation_history),
        "forecast_history": str(forecast_history),
    }

    drift_report.to_csv(runtime_path / "daily_drift_report.csv", index=False)
    selected.to_csv(runtime_path / "selected_windows.csv", index=False)
    human_queue.to_csv(runtime_path / "human_validation_queue.csv", index=False)
    replay_manifest.to_csv(runtime_path / "replay_memory_manifest.csv", index=False)
    _write_json(runtime_path / "model_activation_decision.json", decision)

    artifact_paths = {
        "daily_drift_report": str(runtime_path / "daily_drift_report.csv"),
        "selected_windows": str(runtime_path / "selected_windows.csv"),
        "human_validation_queue": str(runtime_path / "human_validation_queue.csv"),
        "replay_memory_manifest": str(runtime_path / "replay_memory_manifest.csv"),
        "model_activation_decision": str(runtime_path / "model_activation_decision.json"),
    }
    dual_track_plan = None
    if write_dual_track:
        dual_track_plan = build_dual_track_update_plan(
            selected_windows=selected,
            runtime_dir=runtime_path,
            obsidian_dir=obsidian_dir,
        )
        _write_json(runtime_path / "dual_track_update_plan.json", dual_track_plan)
        tracks = {track["track_id"]: track for track in dual_track_plan["tracks"]}
        _write_json(runtime_path / "h_acl_update_manifest.json", tracks["H-ACL"])
        _write_json(runtime_path / "o_acl_update_manifest.json", tracks["O-ACL"])
        artifact_paths.update(
            {
                "dual_track_update_plan": str(runtime_path / "dual_track_update_plan.json"),
                "h_acl_update_manifest": str(runtime_path / "h_acl_update_manifest.json"),
                "o_acl_update_manifest": str(runtime_path / "o_acl_update_manifest.json"),
            }
        )
    note = render_experiment_note(
        note_title=NOTE_TITLE,
        summary=decision,
        artifact_paths=artifact_paths,
        compared_with=[],
        dual_track_plan=dual_track_plan,
    )
    index = render_experiment_index(
        note_title=NOTE_TITLE,
        status="Shadow MVP",
        takeaway=f"Selected {len(selected)} active validation window(s); live model unchanged.",
    )
    (runtime_path / "agent_log_preview.md").write_text(note, encoding="utf-8")
    if obsidian_dir:
        _write_obsidian_files(Path(obsidian_dir), note, index)

    return decision


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Hotel ICON ACL in shadow mode.")
    parser.add_argument("--mode", choices=["shadow"], default="shadow")
    parser.add_argument("--once", action="store_true", help="Run one shadow pass and exit.")
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME_DIR))
    parser.add_argument("--recommendation-history", default=str(DEFAULT_RECOMMENDATION_HISTORY))
    parser.add_argument("--forecast-history", default=str(DEFAULT_FORECAST_HISTORY))
    parser.add_argument("--obsidian-dir", default=None)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--window-hours", type=int, default=2)
    parser.add_argument("--write-dual-track", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    decision = run_shadow(
        recommendation_history=args.recommendation_history,
        forecast_history=args.forecast_history,
        runtime_dir=args.runtime_dir,
        obsidian_dir=args.obsidian_dir,
        top_k=args.top_k,
        window_hours=args.window_hours,
        write_dual_track=args.write_dual_track,
    )
    print(json.dumps(decision, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
