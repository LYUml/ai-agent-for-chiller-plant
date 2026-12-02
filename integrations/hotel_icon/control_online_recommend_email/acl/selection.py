from __future__ import annotations

import pandas as pd


def select_active_windows(drift_report: pd.DataFrame, top_k: int = 3) -> pd.DataFrame:
    if drift_report.empty:
        return pd.DataFrame(columns=list(drift_report.columns) + ["selected_for_update", "human_validation_required", "selection_reason"])
    selected = (
        drift_report.copy()
        .sort_values(["total_drift_score", "operation_drift_score", "prediction_error_score"], ascending=False)
        .head(max(0, int(top_k)))
        .reset_index(drop=True)
    )
    selected["selected_for_update"] = pd.Series([True] * len(selected), dtype=object)
    selected["human_validation_required"] = pd.Series(
        [
            bool(
                row.get("operation_drift_score", 0) > 0
                or row.get("control_relevance_score", 0) > 0
                or row.get("prediction_error_score", 0) > 0
            )
            for _, row in selected.iterrows()
        ],
        dtype=object,
    )
    selected["selection_reason"] = "highest_drift_score"
    return selected
