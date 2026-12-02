from __future__ import annotations

from typing import Any

import pandas as pd


SCORE_COLUMNS = {
    "operation_drift": "operation_drift_score",
    "load_drift": "load_drift_score",
    "prediction_error": "prediction_error_score",
    "weather_drift": "weather_drift_score",
}


def _dominant_category(row: pd.Series) -> str:
    scores: dict[str, float] = {}
    for category, column in SCORE_COLUMNS.items():
        value = row.get(column, 0.0)
        try:
            scores[category] = float(value or 0.0)
        except (TypeError, ValueError):
            scores[category] = 0.0
    category, score = max(scores.items(), key=lambda item: item[1])
    return category if score > 0 else "representative"


def build_replay_memory_manifest(selected_windows: pd.DataFrame, max_per_category: int = 1) -> pd.DataFrame:
    columns = ["category", "window_label", "start_utc", "end_utc", "total_drift_score", "reason"]
    if selected_windows.empty:
        return pd.DataFrame(columns=columns)
    work = selected_windows.copy()
    work["category"] = work.apply(_dominant_category, axis=1)
    work = work.sort_values("total_drift_score", ascending=False)

    rows: list[dict[str, Any]] = []
    seen_windows: set[str] = set()
    category_counts: dict[str, int] = {}
    for _, row in work.iterrows():
        label = str(row.get("window_label", ""))
        category = str(row.get("category", "representative"))
        if not label or label in seen_windows:
            continue
        if category_counts.get(category, 0) >= max(1, int(max_per_category)):
            continue
        seen_windows.add(label)
        category_counts[category] = category_counts.get(category, 0) + 1
        rows.append(
            {
                "category": category,
                "window_label": label,
                "start_utc": row.get("start_utc", ""),
                "end_utc": row.get("end_utc", ""),
                "total_drift_score": row.get("total_drift_score", 0.0),
                "reason": f"selected as {category} replay representative",
            }
        )
    return pd.DataFrame(rows, columns=columns)
