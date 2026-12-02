from __future__ import annotations

from typing import Mapping, Sequence


PROJECT_LINK = "[[Hotel ICON ACL]]"


def render_experiment_note(
    note_title: str,
    summary: Mapping[str, object],
    artifact_paths: Mapping[str, str],
    compared_with: Sequence[str] | None = None,
    dual_track_plan: Mapping[str, object] | None = None,
) -> str:
    comparisons = compared_with or []
    comparison_lines = "\n".join(f"- [[{item}]]" for item in comparisons) if comparisons else "- None"
    artifact_lines = "\n".join(f"- {name}: `{path}`" for name, path in artifact_paths.items()) or "- None"
    dual_track_section = ""
    if dual_track_plan:
        track_lines = []
        for track in dual_track_plan.get("tracks", []):  # type: ignore[union-attr]
            if isinstance(track, Mapping):
                track_lines.append(
                    "- "
                    f"{track.get('track_id')}: "
                    f"{track.get('source_mode', 'unknown_source')}; "
                    f"update = `{track.get('update_frequency', 'unknown')}`; "
                    f"scoring = `{track.get('shadow_scoring_frequency', 'unknown')}`"
                )
        dual_track_section = "\n## Dual-Track Update Policy\n" + ("\n".join(track_lines) or "- None") + "\n"
    selected_count = summary.get("selected_window_count", 0)
    max_score = summary.get("max_total_drift_score", 0)
    activation = summary.get("activation_decision", "shadow_only_no_activation")
    return f"""# {note_title}

Project: {PROJECT_LINK}

## Purpose
Build and audit the first shadow-mode drift-aware active continual learning pass for Hotel ICON load forecasting.

## Hypothesis
Weather, load, operation, and prediction-error drift can identify a small set of high-value windows for human validation and future model updates without changing the live forecasting model.

## Setup
- Dataset: Existing `recommendation_history.jsonl` and `load_forecast_24h_history.jsonl`.
- Model: Existing Hotel ICON load forecaster; no live replacement in this experiment.
- Baseline: Current online forecasting workflow.
- Parameters: window scoring with weather/load/operation/prediction-error components; selected window count = `{selected_count}`.
- Code path: `control_online_recommend_email/acl/acl_runner.py`
- Command: `python3 control_online_recommend_email/acl/acl_runner.py --mode shadow --once --obsidian-dir "<local path>`

## Results
- Main metric: maximum total drift score = `{max_score}`.
- Secondary metrics: selected active windows = `{selected_count}`.
- Best result: generated a human-validation queue and replay memory manifest.
- Failed cases: missing fields are scored as unavailable rather than blocking the shadow run.

## Figures
- Figure: none
- Table: `daily_drift_report.csv`
- Table: `selected_windows.csv`
- Result file: `model_activation_decision.json`

## Interpretation
This is a shadow deployment artifact, not an automatic model update. Selected windows indicate where human validation or data cleaning should be prioritized before any continual model update.
{dual_track_section}

## Comparison
Compared with:
{comparison_lines}

## Decision
Shadow only

Reason: `{activation}` keeps the live model unchanged while collecting evidence for future active continual learning updates.

## Next Step
Review the selected windows and human-validation queue, then decide whether to use those windows in a candidate-model training run.

## Artifact Paths
{artifact_lines}
"""


def render_experiment_index(note_title: str, status: str, takeaway: str) -> str:
    date = note_title.split(" ", 1)[0]
    return f"""# Hotel ICON ACL - Experiment Index

Project: {PROJECT_LINK}

## Current Baseline

- Current live load forecast model remains unchanged.

## Experiment Timeline

| Date | Note | Status | Main takeaway |
|---|---|---|---|
| {date} | [[{note_title}]] | {status} | {takeaway} |

## Result Files

- `control_online_recommend_email/runtime/acl/daily_drift_report.csv`
- `control_online_recommend_email/runtime/acl/selected_windows.csv`
- `control_online_recommend_email/runtime/acl/human_validation_queue.csv`
- `control_online_recommend_email/runtime/acl/replay_memory_manifest.csv`
- `control_online_recommend_email/runtime/acl/model_activation_decision.json`

## Next Recommended Notes

- [[Hotel ICON ACL - Candidate Model Training]]
- [[Hotel ICON ACL - Human Validation Review]]
"""
