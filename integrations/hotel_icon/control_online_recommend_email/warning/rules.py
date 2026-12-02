from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

import pandas as pd


DEFAULT_WARNING_CONFIG: Dict[str, Any] = {
    "point_groups": {
        "site_core": [
            "B4F-SCHWP-MRT",
            "B4F-SCHWP1-3-MST",
            "B4F-SCHWP4-6-MST",
            "EM1-9F-28F-GUEST-FLOWRATE",
            "EM2-B4F-8F-HOTEL-FLOWRATE",
            "EM3-B4F-8F-SCHOOL-FLOWRATE",
            "EM1-9F-28F-GUEST-ST",
            "EM2-B4F-8F-HOTEL-ST",
            "EM3-B4F-8F-SCHOOL-ST",
            "EM1-9F-28F-GUEST-DT",
            "EM2-B4F-8F-HOTEL-DT",
            "EM3-B4F-8F-SCHOOL-DT",
            "RF-WCC1-S",
            "RF-WCC2-S",
            "RF-WCC3-S",
            "RF-WCC4-S",
        ],
        "zone_flow": [
            "EM1-9F-28F-GUEST-FLOWRATE",
            "EM2-B4F-8F-HOTEL-FLOWRATE",
            "EM3-B4F-8F-SCHOOL-FLOWRATE",
        ],
        "zone_dt": [
            "EM1-9F-28F-GUEST-DT",
            "EM2-B4F-8F-HOTEL-DT",
            "EM3-B4F-8F-SCHOOL-DT",
        ],
        "fault_alarm": [
            "B4F-WCC1-TFALM",
            "RF-WCC1-TFALM",
            "B4F-WCC2-TFALM",
            "RF-WCC2-TFALM",
            "B4F-WCC3-TFALM",
            "RF-WCC3-TFALM",
            "B4F-WCC4-TFALM",
            "RF-WCC4-TFALM",
            "RF-CT1-TFALM",
            "RF-CT2-TFALM",
            "RF-CT3-TFALM",
            "RF-CT4-TFALM",
        ],
    },
    "zones": {
        "guest": {
            "flow": "EM1-9F-28F-GUEST-FLOWRATE",
            "dt": "EM1-9F-28F-GUEST-DT",
        },
        "hotel": {
            "flow": "EM2-B4F-8F-HOTEL-FLOWRATE",
            "dt": "EM2-B4F-8F-HOTEL-DT",
        },
        "school": {
            "flow": "EM3-B4F-8F-SCHOOL-FLOWRATE",
            "dt": "EM3-B4F-8F-SCHOOL-DT",
        },
    },
    "equipment": {
        "WCC1": {"status": "RF-WCC1-S", "kw": ["RF-WCC1-KW"], "valve": "RF-WCC1-CHWSVLVS"},
        "WCC2": {"status": "RF-WCC2-S", "kw": ["RF-WCC2-KW"], "valve": "RF-WCC2-CHWSVLVS"},
        "WCC3": {"status": "RF-WCC3-S", "kw": ["RF-WCC3-KW"], "valve": "RF-WCC3-CHWSVLVS"},
        "WCC4": {"status": "RF-WCC4-S", "kw": ["RF-WCC4A-KW", "RF-WCC4B-KW"], "valve": "RF-WCC4-CHWSVLVS"},
    },
    "thresholds": {
        "data_gap_minutes": 20,
        "manual_command_feedback_minutes": 10,
        "chiller_on_kw_threshold": 10,
        "high_chwr_warning_c": 14.0,
        "high_chwr_duration_minutes": 20,
        "high_chwr_consecutive_samples": 2,
        "zone_low_flow_warning_lps": 10.0,
        "zone_low_flow_duration_minutes": 10,
        "low_dt_warning_c": 1.0,
        "low_dt_duration_minutes": 15,
        "dt_check_min_flow_lps": 5.0,
    },
}


def evaluate_warning_rules(
    point_history: pd.DataFrame,
    config: Dict[str, Any],
    *,
    now_utc: Any,
    manual_commands: Optional[pd.DataFrame] = None,
) -> List[Dict[str, Any]]:
    frame = _normalize_point_history(point_history)
    now = pd.Timestamp(now_utc)
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    now = now.tz_convert("UTC")

    events: List[Dict[str, Any]] = []
    events.extend(_evaluate_data_gap(frame, config, now))
    events.extend(_evaluate_high_return_temp(frame, config, now))
    events.extend(_evaluate_zone_low_flow(frame, config, now))
    events.extend(_evaluate_low_delta_t(frame, config, now))
    events.extend(_evaluate_fault_alarm(frame, config, now))
    if manual_commands is not None:
        events.extend(_evaluate_manual_commands(frame, manual_commands, config, now))
    return events


def _normalize_point_history(point_history: pd.DataFrame) -> pd.DataFrame:
    if point_history.empty:
        return pd.DataFrame(columns=["datetime_utc", "object_name", "present_value"])

    required = {"datetime_utc", "object_name", "present_value"}
    missing = required.difference(point_history.columns)
    if missing:
        raise ValueError(f"point_history missing columns: {sorted(missing)}")

    frame = point_history.copy()
    frame["datetime_utc"] = pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce")
    frame["present_value"] = pd.to_numeric(frame["present_value"], errors="coerce")
    frame = frame.dropna(subset=["datetime_utc", "object_name", "present_value"])
    return frame.sort_values("datetime_utc").reset_index(drop=True)


def _point_series(frame: pd.DataFrame, point: str) -> pd.DataFrame:
    return frame.loc[frame["object_name"] == point, ["datetime_utc", "present_value"]].copy()


def _latest_value(frame: pd.DataFrame, point: str) -> Optional[float]:
    series = _point_series(frame, point)
    if series.empty:
        return None
    return float(series.iloc[-1]["present_value"])


def _sum_latest_values(frame: pd.DataFrame, points: Iterable[str]) -> Optional[float]:
    values = [_latest_value(frame, point) for point in points]
    present = [value for value in values if value is not None]
    if not present:
        return None
    return float(sum(present))


def _held_for_duration(
    frame: pd.DataFrame,
    point: str,
    now: pd.Timestamp,
    minutes: float,
    predicate,
) -> tuple[bool, Optional[float]]:
    series = _point_series(frame, point)
    if series.empty:
        return False, None

    start = now - pd.Timedelta(minutes=float(minutes))
    window = series.loc[series["datetime_utc"] >= start]
    if window.empty:
        return False, None

    latest = float(window.iloc[-1]["present_value"])
    if window.iloc[0]["datetime_utc"] > start:
        return False, latest

    values = [float(value) for value in window["present_value"]]
    return all(predicate(value) for value in values), latest


def _event(
    *,
    rule_id: str,
    name: str,
    category: str,
    severity: str,
    message: str,
    point: Optional[str] = None,
    current_value: Optional[float] = None,
    target_equipment: Optional[str] = None,
    evidence: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    event: Dict[str, Any] = {
        "rule_id": rule_id,
        "name": name,
        "category": category,
        "severity": severity,
        "message": message,
        "evidence": evidence or {},
    }
    if point is not None:
        event["point"] = point
    if current_value is not None:
        event["current_value"] = float(current_value)
    if target_equipment is not None:
        event["target_equipment"] = target_equipment
    return event


def _evaluate_data_gap(frame: pd.DataFrame, config: Dict[str, Any], now: pd.Timestamp) -> List[Dict[str, Any]]:
    if frame.empty:
        return [
            _event(
                rule_id="data_gap",
                name="数据中断",
                category="data",
                severity="warning",
                message="整批关键数据没有返回任何记录",
                evidence={"reason": "no_point_rows"},
            )
        ]

    points = set(config["point_groups"]["site_core"])
    relevant = frame.loc[frame["object_name"].isin(points)]
    if relevant.empty:
        return []

    latest = pd.Timestamp(relevant["datetime_utc"].max())
    minutes = round((now - latest).total_seconds() / 60.0, 1)
    threshold = float(config["thresholds"]["data_gap_minutes"])
    if minutes < threshold:
        return []

    return [
        _event(
            rule_id="data_gap",
            name="数据中断",
            category="data",
            severity="warning",
            message=f"整批关键数据 {minutes:.1f} 分钟无更新",
            evidence={"latest_timestamp_utc": latest.isoformat(), "minutes_since_latest": minutes},
        )
    ]


def _evaluate_high_return_temp(frame: pd.DataFrame, config: Dict[str, Any], now: pd.Timestamp) -> List[Dict[str, Any]]:
    threshold = float(config["thresholds"]["high_chwr_warning_c"])
    consecutive_samples = int(config["thresholds"].get("high_chwr_consecutive_samples") or 0)
    point = "B4F-SCHWP-MRT"
    if consecutive_samples > 0:
        series = _point_series(frame, point).tail(consecutive_samples)
        if len(series) < consecutive_samples:
            return []
        values = [float(value) for value in series["present_value"]]
        triggered = all(value >= threshold for value in values)
        latest = values[-1]
    else:
        duration = float(config["thresholds"]["high_chwr_duration_minutes"])
        triggered, latest = _held_for_duration(frame, point, now, duration, lambda value: value >= threshold)
    if not triggered:
        return []

    evidence = {"threshold_c": threshold}
    if consecutive_samples > 0:
        condition = f"{point} >= {threshold:.1f}C 连续 {consecutive_samples} 个采样点"
        evidence["consecutive_samples"] = consecutive_samples
    else:
        duration = float(config["thresholds"]["high_chwr_duration_minutes"])
        condition = f"{point} >= {threshold:.1f}C 持续 {duration:.0f} 分钟"
        evidence["duration_minutes"] = duration

    return [
        _event(
            rule_id="high_return_temp",
            name="回水温度过高",
            category="operation",
            severity="warning",
            point=point,
            current_value=latest,
            message=condition,
            evidence=evidence,
        )
    ]


def _evaluate_zone_low_flow(frame: pd.DataFrame, config: Dict[str, Any], now: pd.Timestamp) -> List[Dict[str, Any]]:
    threshold = float(config["thresholds"]["zone_low_flow_warning_lps"])
    duration = float(config["thresholds"]["zone_low_flow_duration_minutes"])
    events: List[Dict[str, Any]] = []
    for point in config["point_groups"]["zone_flow"]:
        triggered, latest = _held_for_duration(frame, point, now, duration, lambda value: value < threshold)
        if not triggered:
            continue
        events.append(
            _event(
                rule_id="zone_low_flow",
                name="分区流量异常",
                category="operation",
                severity="warning",
                point=point,
                current_value=latest,
                message=f"{point} < {threshold:.1f} L/s 持续 {duration:.0f} 分钟",
                evidence={"threshold_lps": threshold, "duration_minutes": duration},
            )
        )
    return events


def _evaluate_low_delta_t(frame: pd.DataFrame, config: Dict[str, Any], now: pd.Timestamp) -> List[Dict[str, Any]]:
    dt_threshold = float(config["thresholds"]["low_dt_warning_c"])
    flow_threshold = float(config["thresholds"]["dt_check_min_flow_lps"])
    duration = float(config["thresholds"]["low_dt_duration_minutes"])
    events: List[Dict[str, Any]] = []
    for _zone_name, zone in config["zones"].items():
        flow = _latest_value(frame, zone["flow"])
        if flow is None or flow <= flow_threshold:
            continue
        triggered, latest_dt = _held_for_duration(
            frame,
            zone["dt"],
            now,
            duration,
            lambda value: value < dt_threshold,
        )
        if not triggered:
            continue
        events.append(
            _event(
                rule_id="low_delta_t",
                name="DT异常",
                category="operation",
                severity="warning",
                point=zone["dt"],
                current_value=latest_dt,
                message=f"{zone['dt']} < {dt_threshold:.1f}C 且对应 flow > {flow_threshold:.1f} L/s",
                evidence={
                    "threshold_c": dt_threshold,
                    "duration_minutes": duration,
                    "flow_point": zone["flow"],
                    "flow_lps": flow,
                },
            )
        )
    return events


def _evaluate_fault_alarm(frame: pd.DataFrame, config: Dict[str, Any], now: pd.Timestamp) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for point in config["point_groups"]["fault_alarm"]:
        latest = _latest_value(frame, point)
        if latest is None or int(latest) != 1:
            continue
        severity = "critical" if "WCC" in point else "warning"
        events.append(
            _event(
                rule_id="fault_alarm",
                name="设备Fault",
                category="equipment",
                severity=severity,
                point=point,
                current_value=latest,
                message=f"{point} fault alarm active",
            )
        )
    return events


def _evaluate_manual_commands(
    frame: pd.DataFrame,
    manual_commands: pd.DataFrame,
    config: Dict[str, Any],
    now: pd.Timestamp,
) -> List[Dict[str, Any]]:
    if manual_commands.empty:
        return []

    commands = manual_commands.copy()
    commands["command_time_utc"] = pd.to_datetime(commands["command_time_utc"], utc=True, errors="coerce")
    commands = commands.dropna(subset=["command_time_utc", "command_type", "target_equipment"])
    if commands.empty:
        return []

    feedback_minutes = float(config["thresholds"]["manual_command_feedback_minutes"])
    kw_threshold = float(config["thresholds"]["chiller_on_kw_threshold"])
    events: List[Dict[str, Any]] = []
    for _, command in commands.iterrows():
        if now < command["command_time_utc"] + pd.Timedelta(minutes=feedback_minutes):
            continue

        target = str(command["target_equipment"]).strip().upper()
        equipment = config["equipment"].get(target)
        if equipment is None:
            continue

        status = _latest_value(frame, equipment["status"])
        kw = _sum_latest_values(frame, equipment["kw"])
        valve = _latest_value(frame, equipment["valve"])
        command_type = str(command["command_type"]).strip().lower()

        if command_type == "start":
            no_response = (status is None or status < 1) and (kw is None or kw <= kw_threshold) and (valve is None or valve < 1)
        elif command_type == "stop":
            no_response = (status is not None and status >= 1) and (kw is not None and kw > kw_threshold)
        else:
            continue

        if not no_response:
            continue

        events.append(
            _event(
                rule_id="manual_command_no_response",
                name="人工指令反馈异常",
                category="manual_command",
                severity="warning",
                target_equipment=target,
                message=f"{target} 人工{command_type}指令 {feedback_minutes:.0f} 分钟后无合理反馈",
                evidence={
                    "command_type": command_type,
                    "command_time_utc": command["command_time_utc"].isoformat(),
                    "status": status,
                    "kw": kw,
                    "valve": valve,
                    "kw_threshold": kw_threshold,
                },
            )
        )
    return events
