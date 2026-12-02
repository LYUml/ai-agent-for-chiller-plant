"""Pure two-room comfort assessment for hourly Hotel ICON advice."""

from __future__ import annotations

import math
import json
from datetime import datetime, timezone
from typing import Mapping, Sequence

import pandas as pd


LOBBY_POINT = "Hotel_ICON_Lobby_TEMP"
LOUNGE_POINT = "A&B_Lounge_TEMP"
ROOM_POINTS = (LOBBY_POINT, LOUNGE_POINT)


def assess_confirmed_small_only_mode(
    registration: Mapping[str, object] | None,
    row: Mapping[str, object],
) -> dict[str, object]:
    """Recognize the operator's flow bypass only with status and kW evidence."""

    registration = registration or {}
    if not registration.get("confirmed"):
        return {"status": "inactive", "large_unit": None, "manual_review_required": False}
    large = str(registration.get("large_unit") or "")
    confirmed_at = str(registration.get("confirmed_at_hkt") or "").strip()
    try:
        datetime.strptime(confirmed_at, "%Y-%m-%d %H:%M")
        timestamp_valid = True
    except ValueError:
        timestamp_valid = False
    valid_registration = large in {"WCC1", "WCC2", "WCC3"} and timestamp_valid

    def number(key: str) -> float | None:
        try:
            result = float(row.get(key))
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) else None

    big_power = number(f"{large}_kw") if valid_registration else None
    small_power = number("WCC4_kw")
    other_big_off = all(
        number(f"{unit}_status_on") == 0.0
        and number(f"{unit}_kw") is not None
        and number(f"{unit}_kw") <= 10.0
        and number(f"{unit}_chws_valve_on") == 0.0
        for unit in ("WCC1", "WCC2", "WCC3") if unit != large
    )
    evidence_valid = (
        valid_registration
        and other_big_off
        and number(f"{large}_chws_valve_on") == 1.0
        and number(f"{large}_status_on") == 0.0
        and big_power is not None and big_power <= 10.0
        and number("WCC4_status_on") == 1.0
        and small_power is not None and small_power > 10.0
    )
    return {
        "status": "confirmed_small_only" if evidence_valid else "evidence_conflict",
        "large_unit": large if valid_registration else None,
        "confirmed_at_hkt": confirmed_at or None,
        "manual_review_required": True,
    }


def _recent_pair(
    readings: Sequence[tuple[int, float]], now_ts: int
) -> list[tuple[int, float]] | None:
    valid: dict[int, float] = {}
    for raw_time, raw_value in readings:
        try:
            timestamp = int(raw_time)
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if timestamp > now_ts or not math.isfinite(value) or not 10.0 <= value <= 40.0:
            continue
        valid[timestamp] = value
    pair = sorted(valid.items())[-2:]
    if len(pair) != 2:
        return None
    if pair[-1][0] < now_ts - 1800 or pair[-1][0] - pair[-2][0] != 900:
        return None
    return pair


def assess_terminal_comfort(
    readings: Mapping[str, Sequence[tuple[int, float]]], now_ts: int
) -> dict[str, object]:
    """Require two fresh 15-minute readings from both critical rooms."""

    pair_by_point = {
        point: _recent_pair(readings.get(point, ()), int(now_ts))
        for point in ROOM_POINTS
    }
    if any(pair is None for pair in pair_by_point.values()):
        return {
            "status": "unavailable",
            "valid": False,
            "both_cold": False,
            "cold_request": False,
            "hot_request": False,
            "raise_blocked": False,
            "day_downshift_blocked": False,
            "night_downshift_blocked": False,
            "lobby_c": None,
            "lounge_c": None,
            "sample_times_utc": {},
        }

    pairs = {point: pair_by_point[point] for point in ROOM_POINTS}
    latest = {point: pairs[point][-1][1] for point in ROOM_POINTS}
    cold = {point: all(value < 22.0 for _, value in pairs[point]) for point in ROOM_POINTS}
    hot = {point: all(value > 24.0 for _, value in pairs[point]) for point in ROOM_POINTS}
    both_cold = all(cold.values())
    cold_request = any(
        cold[point] and latest[other] < 23.5
        for point, other in ((LOBBY_POINT, LOUNGE_POINT), (LOUNGE_POINT, LOBBY_POINT))
    )
    hot_request = any(
        hot[point] and latest[other] > 22.5
        for point, other in ((LOBBY_POINT, LOUNGE_POINT), (LOUNGE_POINT, LOBBY_POINT))
    )
    if both_cold:
        status = "both_cold"
    elif any(cold.values()) and any(hot.values()):
        status = "mixed"
    elif hot_request:
        status = "hot"
    elif cold_request:
        status = "cold"
    else:
        status = "in_band"
    if status == "mixed":
        cold_request = False
        hot_request = False
    return {
        "status": status,
        "valid": True,
        "both_cold": both_cold,
        "cold_request": cold_request,
        "hot_request": hot_request,
        "raise_blocked": any(value >= 23.5 for value in latest.values()),
        "day_downshift_blocked": any(value >= 23.5 for value in latest.values()),
        "night_downshift_blocked": any(value > 24.0 for value in latest.values()),
        "lobby_c": latest[LOBBY_POINT],
        "lounge_c": latest[LOUNGE_POINT],
        "sample_times_utc": {point: [ts for ts, _ in pairs[point]] for point in ROOM_POINTS},
    }


def build_comfort_flux(bucket: str, now_ts: int) -> str:
    """Read the last hour of 15-minute indoor temperature means."""

    complete_stop = int(now_ts) // 900 * 900
    start = datetime.fromtimestamp(complete_stop - 3600, timezone.utc).isoformat()
    stop = datetime.fromtimestamp(complete_stop, timezone.utc).isoformat()
    return f'''from(bucket: {json.dumps(bucket)})
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "hotelicon_points")
  |> filter(fn: (r) => contains(value: r._field, set: {json.dumps(list(ROOM_POINTS))}))
  |> aggregateWindow(every: 15m, fn: mean, createEmpty: false, timeSrc: "_stop")
  |> keep(columns: ["_time", "_field", "_value"])
'''


def comfort_from_frame(frame: pd.DataFrame, now_ts: int) -> dict[str, object]:
    readings: dict[str, list[tuple[int, float]]] = {name: [] for name in ROOM_POINTS}
    if not frame.empty and {"_time", "_field", "_value"}.issubset(frame.columns):
        for _, row in frame.iterrows():
            point = str(row["_field"])
            if point not in readings:
                continue
            stamp = pd.to_datetime(row["_time"], utc=True, errors="coerce")
            if pd.isna(stamp):
                continue
            try:
                readings[point].append((int(stamp.timestamp()), float(row["_value"])))
            except (TypeError, ValueError):
                continue
    return assess_terminal_comfort(readings, int(now_ts))


def fetch_terminal_comfort(fetcher: object, now_ts: int) -> dict[str, object]:
    """Use the existing Influx client for a read-only comfort snapshot."""

    frame = fetcher._query_csv(build_comfort_flux(fetcher.bucket, now_ts))
    return comfort_from_frame(frame, now_ts)


def apply_comfort_to_sensors(sensors: object, snapshot: Mapping[str, object]) -> None:
    """Pass a validated snapshot into the existing supervisor input."""

    for field, key in (
        ("terminal_lobby_c", "lobby_c"),
        ("terminal_lounge_c", "lounge_c"),
        ("terminal_comfort_status", "status"),
        ("terminal_cold_request", "cold_request"),
        ("terminal_hot_request", "hot_request"),
        ("terminal_raise_blocked", "raise_blocked"),
        ("terminal_day_downshift_blocked", "day_downshift_blocked"),
        ("terminal_night_downshift_blocked", "night_downshift_blocked"),
    ):
        setattr(sensors, field, snapshot.get(key))


def build_manual_comfort_advice(
    snapshot: Mapping[str, object],
    actual_on: Sequence[str],
    current_load_kw: float | None,
    forecast_2h_peak_kw: float | None,
    small_nominal_capacity_kw: float,
) -> dict[str, object]:
    """Describe an operator-only option without changing automatic staging."""

    one_large = len(actual_on) == 1 and actual_on[0] in {"WCC1", "WCC2", "WCC3"}
    manual_option = bool(snapshot.get("both_cold")) and one_large
    loads = []
    for value in (current_load_kw, forecast_2h_peak_kw):
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            loads.append(number)
    overload = bool(manual_option and loads and max(loads) > float(small_nominal_capacity_kw))
    return {
        "manual_small_only_option": manual_option,
        "message": (
            "请现场评估切换为单台小机；停大机后保持大机冷冻水阀打开，以维持流量。"
            if manual_option else ""
        ),
        "current_load_kw": current_load_kw,
        "forecast_2h_peak_kw": forecast_2h_peak_kw,
        "small_unit_nominal_capacity_kw": float(small_nominal_capacity_kw),
        "small_unit_available_capacity_status": "unverified",
        "overload_warning": overload,
        "command_published": False,
    }
