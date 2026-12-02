from __future__ import annotations

import json
from typing import Any

import pandas as pd


def build_expected_equipment_context(
    *,
    reader: Any,
    bucket: str,
    now_utc: Any,
    sources: dict[str, Any],
) -> dict[str, Any]:
    """从外部推荐/指令数据源读取“期待设备状态”，供规则引擎比较现场反馈。"""

    context: dict[str, Any] = {}
    now = _to_utc_timestamp(now_utc)
    for source_id, source in (sources or {}).items():
        source_payload = dict(source or {})
        if not source_payload.get("enabled", True):
            continue
        measurement = str(source_payload.get("measurement") or "")
        equipment = [str(item) for item in source_payload.get("equipment", [])]
        if not measurement or not equipment:
            continue
        field_map = _expected_field_map(equipment, source_payload)
        raw = _read_expected_fields(
            reader=reader,
            bucket=str(source_payload.get("influx_bucket") or bucket),
            measurement=measurement,
            fields=list(field_map.values()),
            start=(now - pd.Timedelta(minutes=int(source_payload.get("history_minutes", 180)))).isoformat(),
            stop=now.isoformat(),
        )
        latest = _latest_expected_row(raw, field_map)
        if latest is None:
            continue
        timestamp, expected = latest
        context[str(source_id)] = {
            "timestamp_utc": timestamp.isoformat(),
            "expected": expected,
            "measurement": measurement,
        }
    return context


def _expected_field_map(equipment: list[str], source: dict[str, Any]) -> dict[str, str]:
    explicit_fields = source.get("fields") or {}
    field_template = str(source.get("field_template") or "{equipment}_recommended")
    return {
        equipment_id: str(explicit_fields.get(equipment_id) or field_template.format(equipment=equipment_id))
        for equipment_id in equipment
    }


def _read_expected_fields(
    *,
    reader: Any,
    bucket: str,
    measurement: str,
    fields: list[str],
    start: str,
    stop: str,
) -> pd.DataFrame:
    quoted_fields = json.dumps(list(dict.fromkeys(fields)), ensure_ascii=False)
    flux = f'''
from(bucket: "{bucket}")
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted_fields}))
  |> aggregateWindow(every: 1m, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
'''
    return reader.query_csv(flux)


def _latest_expected_row(
    raw: pd.DataFrame,
    field_map: dict[str, str],
) -> tuple[pd.Timestamp, dict[str, int]] | None:
    if raw.empty:
        return None
    time_col = "_time" if "_time" in raw.columns else "datetime_utc"
    if time_col not in raw.columns:
        return None
    frame = raw.copy()
    frame[time_col] = pd.to_datetime(frame[time_col], utc=True, errors="coerce")
    frame = frame.dropna(subset=[time_col]).sort_values(time_col)
    for _, row in frame.iloc[::-1].iterrows():
        expected: dict[str, int] = {}
        for equipment_id, field in field_map.items():
            value = row.get(field)
            if pd.isna(value):
                continue
            expected[equipment_id] = int(float(value) >= 0.5)
        if expected:
            return pd.Timestamp(row[time_col]), expected
    return None


def _to_utc_timestamp(timestamp: Any) -> pd.Timestamp:
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert("UTC")
