from __future__ import annotations

import operator
from typing import Any, Callable

import pandas as pd

from warning_engine.models import RuleSpec, WarningEvent


OPERATORS: dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


def evaluate_rules(
    history: pd.DataFrame,
    rules: list[RuleSpec],
    *,
    now_utc: Any,
    expected_context: dict[str, Any] | None = None,
) -> list[WarningEvent]:
    """用标准点位历史数据逐条计算通用规则。"""

    frame = _normalize_history(history)
    now = pd.Timestamp(now_utc)
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    now = now.tz_convert("UTC")
    events: list[WarningEvent] = []
    for rule in rules:
        if rule.type == "threshold_consecutive":
            event = _evaluate_threshold_consecutive(frame, rule)
        elif rule.type == "conditional_threshold_consecutive":
            event = _evaluate_conditional_threshold_consecutive(frame, rule)
        elif rule.type == "value_active":
            event = _evaluate_value_active(frame, rule)
        elif rule.type == "stale_all_points":
            event = _evaluate_stale_all_points(frame, rule, now)
        elif rule.type == "expected_equipment_mismatch":
            event = _evaluate_expected_equipment_mismatch(frame, rule, now, expected_context or {})
        else:
            raise ValueError(f"unknown rule type: {rule.type}")
        if event is not None:
            events.append(event)
    return events


def _normalize_history(history: pd.DataFrame) -> pd.DataFrame:
    if history.empty:
        return pd.DataFrame(columns=["datetime_utc", "canonical_point", "present_value"])
    required = {"datetime_utc", "canonical_point", "present_value"}
    missing = required.difference(history.columns)
    if missing:
        raise ValueError(f"history missing columns: {sorted(missing)}")
    frame = history.copy()
    frame["datetime_utc"] = pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce")
    frame["present_value"] = pd.to_numeric(frame["present_value"], errors="coerce")
    return frame.dropna(subset=["datetime_utc", "canonical_point", "present_value"]).sort_values("datetime_utc")


def _point_series(frame: pd.DataFrame, point: str) -> pd.DataFrame:
    return frame.loc[frame["canonical_point"] == point, ["datetime_utc", "present_value"]].copy()


def _evaluate_threshold_consecutive(frame: pd.DataFrame, rule: RuleSpec) -> WarningEvent | None:
    consecutive_samples = int(rule.params.get("consecutive_samples", 1))
    threshold = float(rule.params["threshold"])
    op_text = str(rule.params.get("operator", ">="))
    compare = OPERATORS[op_text]
    series = _point_series(frame, rule.point).tail(consecutive_samples)
    if len(series) < consecutive_samples:
        return None
    values = [float(value) for value in series["present_value"]]
    if not all(compare(value, threshold) for value in values):
        return None
    current_value = values[-1]
    return WarningEvent(
        rule_id=rule.id,
        name=rule.name,
        category=rule.category,
        severity=rule.severity,
        canonical_point=rule.point,
        current_value=current_value,
        message=f"{rule.point} {op_text} {threshold:g} 连续 {consecutive_samples} 个采样点",
        advice=rule.advice,
        evidence={"threshold": threshold, "operator": op_text, "consecutive_samples": consecutive_samples},
    )


def _evaluate_conditional_threshold_consecutive(frame: pd.DataFrame, rule: RuleSpec) -> WarningEvent | None:
    """计算类似“DT < 1，并且对应 flow > 5”的跨点条件规则。"""

    consecutive_samples = int(rule.params.get("consecutive_samples", 1))
    threshold = float(rule.params["threshold"])
    op_text = str(rule.params.get("operator", ">="))
    compare = OPERATORS[op_text]
    condition_point = str(rule.params["condition_point"])
    condition_threshold = float(rule.params["condition_threshold"])
    condition_op_text = str(rule.params.get("condition_operator", ">="))
    condition_compare = OPERATORS[condition_op_text]

    value_series = _point_series(frame, rule.point).tail(consecutive_samples)
    condition_series = _point_series(frame, condition_point).tail(consecutive_samples)
    if len(value_series) < consecutive_samples or len(condition_series) < consecutive_samples:
        return None

    value_samples = _samples_by_time(value_series)
    condition_samples = _samples_by_time(condition_series)
    # 主点位和条件点位必须按时间对齐，避免两个不同时刻的数据被误判成同一次触发。
    shared_times = sorted(set(value_samples).intersection(condition_samples))[-consecutive_samples:]
    if len(shared_times) < consecutive_samples:
        return None

    values = [value_samples[timestamp] for timestamp in shared_times]
    condition_values = [condition_samples[timestamp] for timestamp in shared_times]
    if not all(compare(value, threshold) for value in values):
        return None
    if not all(condition_compare(value, condition_threshold) for value in condition_values):
        return None

    current_value = values[-1]
    return WarningEvent(
        rule_id=rule.id,
        name=rule.name,
        category=rule.category,
        severity=rule.severity,
        canonical_point=rule.point,
        current_value=current_value,
        message=(
            f"{rule.point} {op_text} {threshold:g} 且 {condition_point} "
            f"{condition_op_text} {condition_threshold:g} 连续 {consecutive_samples} 个采样点"
        ),
        advice=rule.advice,
        evidence={
            "threshold": threshold,
            "operator": op_text,
            "condition_point": condition_point,
            "condition_threshold": condition_threshold,
            "condition_operator": condition_op_text,
            "consecutive_samples": consecutive_samples,
        },
    )


def _evaluate_value_active(frame: pd.DataFrame, rule: RuleSpec) -> WarningEvent | None:
    series = _point_series(frame, rule.point)
    if series.empty:
        return None
    current_value = float(series.iloc[-1]["present_value"])
    active_value = float(rule.params.get("active_value", 1))
    if current_value != active_value:
        return None
    if _is_suppressed(frame, rule):
        return None
    return WarningEvent(
        rule_id=rule.id,
        name=rule.name,
        category=rule.category,
        severity=rule.severity,
        canonical_point=rule.point,
        current_value=current_value,
        message=f"{rule.point} active value = {active_value:g}",
        advice=rule.advice,
        evidence={"active_value": active_value},
    )


def _is_suppressed(frame: pd.DataFrame, rule: RuleSpec) -> bool:
    suppress_point = rule.params.get("suppress_when_point")
    if not suppress_point:
        return False
    series = _point_series(frame, str(suppress_point))
    if series.empty:
        return False
    current_value = float(series.iloc[-1]["present_value"])
    suppress_active_value = float(rule.params.get("suppress_active_value", 1))
    return current_value == suppress_active_value


def _samples_by_time(series: pd.DataFrame) -> dict[pd.Timestamp, float]:
    samples: dict[pd.Timestamp, float] = {}
    for row in series.itertuples(index=False):
        samples[pd.Timestamp(row.datetime_utc)] = float(row.present_value)
    return samples


def _evaluate_expected_equipment_mismatch(
    frame: pd.DataFrame,
    rule: RuleSpec,
    now: pd.Timestamp,
    expected_context: dict[str, Any],
) -> WarningEvent | None:
    """比较“数据库里的期待设备组合”和“现场最新设备状态”。"""

    source_id = str(rule.params.get("expected_source") or "default")
    source_payload = expected_context.get(source_id) or {}
    expected = source_payload.get("expected") or {}
    expected_ts = source_payload.get("timestamp_utc")
    if not expected or not expected_ts:
        return None

    timestamp = pd.to_datetime(expected_ts, utc=True, errors="coerce")
    if pd.isna(timestamp):
        return None
    minutes_since_expected = round(float((now - timestamp).total_seconds() / 60.0), 1)
    grace_minutes = float(rule.params.get("grace_minutes", 30))
    if minutes_since_expected < grace_minutes:
        return None
    fresh_minutes = rule.params.get("fresh_minutes")
    if fresh_minutes is not None and minutes_since_expected > float(fresh_minutes):
        return None

    equipment = [str(item) for item in rule.params.get("equipment", [])]
    actual_points = {str(key): str(value) for key, value in dict(rule.params.get("actual_points", {})).items()}
    actual_on_threshold = float(rule.params.get("actual_on_threshold", 0.5))
    expected_map: dict[str, int] = {}
    actual_map: dict[str, int] = {}
    mismatches: list[str] = []

    for equipment_id in equipment:
        if equipment_id not in expected:
            continue
        actual_point = actual_points.get(equipment_id)
        if not actual_point:
            continue
        series = _point_series(frame, actual_point)
        if series.empty:
            continue
        expected_value = int(float(expected[equipment_id]) >= 0.5)
        actual_value = int(float(series.iloc[-1]["present_value"]) >= actual_on_threshold)
        expected_map[equipment_id] = expected_value
        actual_map[equipment_id] = actual_value
        if expected_value == actual_value:
            continue
        if expected_value == 1:
            mismatches.append(f"{equipment_id} 应开但未开")
        else:
            mismatches.append(f"{equipment_id} 应停但仍开")

    if not mismatches:
        return None

    expected_combo = _equipment_combo_text(expected_map)
    actual_combo = _equipment_combo_text(actual_map)
    return WarningEvent(
        rule_id=rule.id,
        name=rule.name,
        category=rule.category,
        severity=rule.severity,
        canonical_point="*",
        message=f"期待组合 {expected_combo}；现场组合 {actual_combo}；不一致：{', '.join(mismatches)}",
        advice=rule.advice,
        evidence={
            "expected_source": source_id,
            "expected_timestamp_utc": timestamp.isoformat(),
            "minutes_since_expected": minutes_since_expected,
            "grace_minutes": grace_minutes,
            "expected": expected_map,
            "actual": actual_map,
            "mismatches": mismatches,
        },
    )


def _equipment_combo_text(values: dict[str, int]) -> str:
    active = [equipment_id for equipment_id, value in values.items() if int(value) == 1]
    return ",".join(active) if active else "全停"


def _evaluate_stale_all_points(frame: pd.DataFrame, rule: RuleSpec, now: pd.Timestamp) -> WarningEvent | None:
    """当整批监控点位的最新数据太旧时触发数据中断 warning。"""

    if frame.empty:
        return WarningEvent(
            rule_id=rule.id,
            name=rule.name,
            category=rule.category,
            severity=rule.severity,
            message="没有返回任何数据",
            advice=rule.advice,
            evidence={"reason": "empty_history"},
        )
    latest = pd.Timestamp(frame["datetime_utc"].max())
    minutes = round((now - latest).total_seconds() / 60.0, 1)
    max_age = float(rule.params["max_age_minutes"])
    if minutes < max_age:
        return None
    return WarningEvent(
        rule_id=rule.id,
        name=rule.name,
        category=rule.category,
        severity=rule.severity,
        message=f"整批关键数据 {minutes:.1f} 分钟无更新",
        advice=rule.advice,
        evidence={"latest_timestamp_utc": latest.isoformat(), "minutes_since_latest": minutes},
    )
