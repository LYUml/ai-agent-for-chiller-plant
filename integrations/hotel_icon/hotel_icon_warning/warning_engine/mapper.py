from __future__ import annotations

import pandas as pd

from warning_engine.models import WarningEngineConfig


def map_raw_history_to_canonical(raw_history: pd.DataFrame, config: WarningEngineConfig) -> pd.DataFrame:
    """把原始 long-form 数据转换成规则层使用的标准点位 long-form 数据。"""

    if raw_history.empty:
        return pd.DataFrame(columns=["datetime_utc", "canonical_point", "source_name", "present_value"])

    required = {"datetime_utc", "object_name", "present_value"}
    missing = required.difference(raw_history.columns)
    if missing:
        raise ValueError(f"raw_history missing columns: {sorted(missing)}")

    source_to_canonical = _build_source_to_canonical(config)
    frame = raw_history.copy()
    frame["datetime_utc"] = pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce")
    frame["present_value"] = pd.to_numeric(frame["present_value"], errors="coerce")
    frame["canonical_point"] = frame["object_name"].map(source_to_canonical)
    frame = frame.rename(columns={"object_name": "source_name"})
    frame = frame.dropna(subset=["datetime_utc", "canonical_point", "present_value"])
    return frame[["datetime_utc", "canonical_point", "source_name", "present_value"]].sort_values(
        ["datetime_utc", "canonical_point"]
    ).reset_index(drop=True)


def _build_source_to_canonical(config: WarningEngineConfig) -> dict[str, str]:
    # 完成这一步后，规则层就不会再看到项目现场的原始点位名。
    raw_to_source = {raw_id: raw_point.source_name for raw_id, raw_point in config.raw_points.items()}
    source_to_canonical: dict[str, str] = {}
    for canonical_name, canonical_point in config.canonical_points.items():
        source_to_canonical[raw_to_source[canonical_point.raw]] = canonical_name
    return source_to_canonical
