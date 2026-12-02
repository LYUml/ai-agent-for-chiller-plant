from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import sleep, time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from influxdb_client import InfluxDBClient, WritePrecision

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from chiller_control import (
    CHILLERS,
    LAG_HISTORY,
    TOWERS,
    add_load_lags,
    build_controller,
    hydrate_state_from_history,
    load_forecaster_safe,
    load_supervisor_state,
    row_to_sensors,
    save_supervisor_state,
)
from calculated_chwr import calculate_independent_chwr
from display_units import display_actual_on_map
from terminal_comfort import (
    apply_comfort_to_sensors,
    assess_confirmed_small_only_mode,
    assess_terminal_comfort,
    build_manual_comfort_advice,
    fetch_terminal_comfort,
)
from pump_rotation_advisor import (
    accumulate_runtime,
    evaluate_rotation,
    initialize_from_history,
    load_state as load_pump_rotation_state,
    reconcile_outstanding_rotation,
    save_state as save_pump_rotation_state,
)
from cwp_rotation_advisor import (
    accumulate_runtime as accumulate_cwp_runtime,
    evaluate_rotation as evaluate_cwp_rotation,
    initialize_from_history as initialize_cwp_from_history,
    load_state as load_cwp_rotation_state,
    reconcile_outstanding_rotation as reconcile_cwp_outstanding_rotation,
    save_state as save_cwp_rotation_state,
)

DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_BUCKET = ""
DEFAULT_TOKEN = ""
DEFAULT_MEASUREMENT = "bacnet_points"
DEFAULT_PUBLISH_MEASUREMENT = "ddc_command_publish"
DEFAULT_PREDICTION_MEASUREMENT = "load_prediction_publish"
DEFAULT_CHWS_SP_MEASUREMENT = "AI recommandation chilled water supply temperature"
DEFAULT_SEQUENCE_RECOMMENDATION_MEASUREMENT = "chiller_sequence_recommendation"
DEFAULT_SIMULATE_TEST_MEASUREMENT = "simulate test"
DEFAULT_SIMULATE_TEST_CURRENT_SEQUENCE = "1243"
DEFAULT_SEQUENCE_DEMAND_GAP_S = 5
DEFAULT_STOP_START_GAP_S = 10 * 60
DEFAULT_OBJECT_TAG = "object_name"
DEFAULT_VALUE_FIELD = "present_value"
FLUX_AGGREGATE_FUNCTIONS = frozenset({"last", "mean", "min", "max", "median"})
FLUX_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CHWP_DPST1_SP_TABLE_KPA = {
    1: 180.0,
    2: 180.0,
    3: 180.0,
    4: 180.0,
}
CHWP_DPST2_SP_TABLE_KPA = {
    1: 100.0,
    2: 100.0,
    3: 100.0,
    4: 100.0,
}
CHILLER_ON_KW_THRESHOLD = 10.0
DEFAULT_POINT_SOURCE = "field"
DEFAULT_REQUIRED_POINTS_XLSX = str(Path(CURRENT_DIR) / "required_point.xlsx")
DEFAULT_RECOMMENDATION_HISTORY_PATH = str(Path(CURRENT_DIR) / "runtime" / "recommendation_history.jsonl")
DEFAULT_ONLINE_CONFIG_JSON = str(Path(CURRENT_DIR) / "runtime" / "online_config.json")
DEFAULT_CAPACITY_SHADOW_RUNTIME_DIR = str(Path(CURRENT_DIR) / "runtime" / "capacity_shadow")

DEFAULT_METEOSTAT_LAT = 22.3009
DEFAULT_METEOSTAT_LON = 114.1773
DEFAULT_METEOSTAT_ALT = 10.0
DEFAULT_METEOSTAT_STATION_LIMIT = 8
DEFAULT_WEATHER_PREDICTION_LAG_MINUTES = 60
DEFAULT_WEATHER_FALLBACK_TEMP_C = 28.0
DEFAULT_WEATHER_FALLBACK_RHUM = 80.0
DEFAULT_LAST_SUCCESS_WEATHER_JSON = str(Path(CURRENT_DIR) / "runtime" / "last_success_weather.json")
DEFAULT_HKO_OCF_URL = "https://maps.weather.gov.hk/ocf/index_uc.html?station=HKO"
DEFAULT_24H_MODEL_PATH = str(Path(CURRENT_DIR) / "models" / "XGB_24h_96pts_Load_Forecast_HK.pkl")
HONG_KONG_TZ = ZoneInfo("Asia/Hong_Kong")
CHW_LOAD_KW_PER_LPS_C = 4.186


def _flux_string_literal(value: Any) -> str:
    """Encode an untrusted value as one Flux string literal."""
    return json.dumps(str(value), ensure_ascii=False)


def _validate_flux_identifier(value: Any, name: str) -> str:
    text = str(value)
    if not FLUX_IDENTIFIER_RE.fullmatch(text):
        raise ValueError(f"{name} must be a simple Flux identifier")
    return text


def _coalesce_influx_query_frames(frames: List[pd.DataFrame]) -> pd.DataFrame:
    nonempty = [frame.copy() for frame in frames if isinstance(frame, pd.DataFrame) and not frame.empty]
    if not nonempty:
        return pd.DataFrame()
    combined = pd.concat(nonempty, ignore_index=True, sort=False)
    if "_time" not in combined.columns or not combined["_time"].duplicated().any():
        return combined.reset_index(drop=True)

    rows: List[Dict[str, Any]] = []
    metadata_columns = {"result", "table"}
    for timestamp, group in combined.groupby("_time", sort=False, dropna=False):
        row: Dict[str, Any] = {"_time": timestamp}
        for column in combined.columns:
            if column == "_time":
                continue
            values = group[column].dropna().tolist()
            if not values:
                row[column] = pd.NA
                continue
            first = values[0]
            if column not in metadata_columns and any(value != first for value in values[1:]):
                raise RuntimeError(
                    f"conflicting Influx values for _time={timestamp!r}, column={column!r}"
                )
            row[column] = first
        rows.append(row)
    return pd.DataFrame(rows, columns=combined.columns)

ZONE_FLOW_POINTS = {
    "guest": "EM1-9F-28F-GUEST-FLOWRATE",
    "hotel": "EM2-B4F-8F-HOTEL-FLOWRATE",
    "school": "EM3-B4F-8F-SCHOOL-FLOWRATE",
}
ZONE_SUPPLY_TEMP_POINTS = {
    "guest": "EM1-9F-28F-GUEST-ST",
    "hotel": "EM2-B4F-8F-HOTEL-ST",
    "school": "EM3-B4F-8F-SCHOOL-ST",
}
ZONE_DELTA_T_POINTS = {
    "guest": "EM1-9F-28F-GUEST-DT",
    "hotel": "EM2-B4F-8F-HOTEL-DT",
    "school": "EM3-B4F-8F-SCHOOL-DT",
}
WCC_STATUS_POINTS = {
    "WCC1": "RF-WCC1-S",
    "WCC2": "RF-WCC2-S",
    "WCC3": "RF-WCC3-S",
    "WCC4": "RF-WCC4-S",
}
WCC_CHWS_VALVE_POINTS = {
    "WCC1": "RF-WCC1-CHWSVLVS",
    "WCC2": "RF-WCC2-CHWSVLVS",
    "WCC3": "RF-WCC3-CHWSVLVS",
    "WCC4": "RF-WCC4-CHWSVLVS",
}
WCC_POWER_POINTS = {
    "WCC1": ["RF-WCC1-KW"],
    "WCC2": ["RF-WCC2-KW"],
    "WCC3": ["RF-WCC3-KW"],
    "WCC4": ["RF-WCC4A-KW", "RF-WCC4B-KW"],
}
WCC_FAULT_POINTS = {f"WCC{i}": f"B4F-WCC{i}-CE" for i in range(1, 5)}
WCC_AUTO_POINTS = {
    "WCC1": "RF-WCC1-AMS",
    "WCC2": "RF-WCC2-AMS",
    "WCC3": "RF-WCC3-AMS",
    "WCC4": "RF-WCC4-AMS",
}
TOWER_SUPPLY_POINTS = {f"CT{i}": f"RF-CT{i}-SWT" for i in range(1, 5)}
TOWER_RETURN_POINTS = {f"CT{i}": f"RF-CT{i}-RWT" for i in range(1, 5)}
TOWER_FAN_STAGE_POINTS = {
    "CT1": ["RF-CT1-F1S", "RF-CT1-F2S"],
    "CT2": ["RF-CT2-F1S", "RF-CT2-F2S"],
    "CT3": ["RF-CT3-F1S", "RF-CT3-F2S"],
    "CT4": ["RF-CT4-HSPDS", "RF-CT4-LSPDS"],
}
TOWER_FAULT_POINTS = {f"CT{i}": f"RF-CT{i}-CE" for i in range(1, 5)}
CWP_RUN_POINTS = [f"B4F-CWP{i}-RNS" for i in range(1, 7)]
CWP_CMD_POINTS = [f"B4F-CWP{i}-C" for i in range(1, 7)]
CWP_RUN_STATUS_POINTS = {idx: f"B4F-CWP{idx}-RNS" for idx in range(1, 7)}
CWP_FAULT_POINTS = {idx: f"B4F-CWP{idx}-CE" for idx in range(1, 7)}
PCHWP_RUN_POINTS = (
    [f"B4F-PCHWP{i}-RNS" for i in range(1, 7)]
    + [f"B4F-PCHWP-{i}-RNS" for i in range(1, 7)]
)
PCHWP_CMD_POINTS = (
    [f"B4F-PCHWP{i}-C" for i in range(1, 7)]
    + [f"B4F-PCHWP-{i}-C" for i in range(1, 7)]
)
CHWP_RUN_POINTS = [f"B4F-SCHWP{i}-RNS" for i in range(1, 7)] + PCHWP_RUN_POINTS
CHWP_CMD_POINTS = [f"B4F-SCHWP{i}-C" for i in range(1, 7)] + PCHWP_CMD_POINTS
PCHWP_CMD_POINTS_BY_INDEX = {
    idx: [f"B4F-PCHWP{idx}-C", f"B4F-PCHWP-{idx}-C"]
    for idx in range(1, 7)
}
PCHWP_RUN_POINTS_BY_INDEX = {
    idx: [f"B4F-PCHWP{idx}-RNS", f"B4F-PCHWP-{idx}-RNS"]
    for idx in range(1, 7)
}
PCHWP_ACTUAL_POINTS_BY_INDEX = {
    idx: PCHWP_CMD_POINTS_BY_INDEX[idx] + PCHWP_RUN_POINTS_BY_INDEX[idx]
    for idx in range(1, 7)
}
PCHWP_BIG_CMD_INDICES = (1, 2, 3, 4)
PCHWP_SMALL_CMD_INDICES = (5, 6)
SCHWP_DP_POINTS = [f"B4F-SCHWP{i}-DP" for i in range(1, 7)]
TOTAL_KW_POINTS = ["B4F-CH-TOTKW", "Hotel icon Point Transfer NEW:TOTKW"]
CHW_RETURN_POINTS = ["B4F-SCHWP-MRT"]
CHW_SUPPLY_POINTS = ["B4F-SCHWP1-3-MST", "B4F-SCHWP4-6-MST"]
FIELD_CHWS_SP_POINTS: List[str] = []
SCHWP_STATUS_POINTS = {
    idx: [f"B4F-SCHWP{idx}-RNS", f"B4F-SCHWP{idx}-C"]
    for idx in range(1, 7)
}
SCHWP_RUN_STATUS_POINTS = {
    idx: f"B4F-SCHWP{idx}-RNS"
    for idx in range(1, 7)
}
SCHWP_FAULT_POINTS = {
    idx: f"B4F-SHCWP{idx}-CE"
    for idx in range(1, 7)
}


def _all_bacnet_objects() -> List[str]:
    names: List[str] = []
    groups = [
        ZONE_FLOW_POINTS,
        ZONE_SUPPLY_TEMP_POINTS,
        ZONE_DELTA_T_POINTS,
        WCC_STATUS_POINTS,
        WCC_CHWS_VALVE_POINTS,
        WCC_AUTO_POINTS,
        TOWER_SUPPLY_POINTS,
        TOWER_RETURN_POINTS,
    ]
    for group in groups:
        names.extend(group.values())

    for group in [WCC_POWER_POINTS, TOWER_FAN_STAGE_POINTS]:
        for values in group.values():
            names.extend(values)

    names.extend(WCC_FAULT_POINTS.values())
    names.extend(TOWER_FAULT_POINTS.values())
    names.extend(SCHWP_FAULT_POINTS.values())
    names.extend(CWP_FAULT_POINTS.values())

    names.extend(CWP_RUN_POINTS + CWP_CMD_POINTS)
    names.extend(CHWP_RUN_POINTS + CHWP_CMD_POINTS)
    names.extend(SCHWP_DP_POINTS)
    names.extend(TOTAL_KW_POINTS)
    names.extend(CHW_RETURN_POINTS)
    names.extend(CHW_SUPPLY_POINTS)
    names.extend(FIELD_CHWS_SP_POINTS)
    return sorted(set(names))


def _decision_bacnet_objects() -> List[str]:
    """Return the robust point set for chiller, CHWST, and CT advice decisions."""
    names: List[str] = []
    for group in [
        ZONE_FLOW_POINTS,
        ZONE_SUPPLY_TEMP_POINTS,
        ZONE_DELTA_T_POINTS,
        WCC_STATUS_POINTS,
        WCC_CHWS_VALVE_POINTS,
        WCC_AUTO_POINTS,
    ]:
        names.extend(group.values())

    for group in [WCC_POWER_POINTS]:
        for values in group.values():
            names.extend(values)

    for group in [TOWER_FAN_STAGE_POINTS]:
        for values in group.values():
            names.extend(values)

    names.extend(WCC_FAULT_POINTS.values())
    names.extend(TOWER_SUPPLY_POINTS.values())
    names.extend(TOWER_RETURN_POINTS.values())
    names.extend(TOWER_FAULT_POINTS.values())
    names.extend(SCHWP_RUN_STATUS_POINTS.values())
    names.extend(SCHWP_FAULT_POINTS.values())
    names.extend(CWP_RUN_STATUS_POINTS.values())
    names.extend(CWP_FAULT_POINTS.values())
    names.extend(CHW_RETURN_POINTS)
    names.extend(CHW_SUPPLY_POINTS)
    return sorted(set(names))


DEFAULT_BACNET_OBJECTS = _decision_bacnet_objects()

##确认你要访问哪个 org，从 Influx 查询历史点位数据，把控制结果或预测结果写回 Influx
class InfluxFetcher:
    def __init__(
        self,
        base_url: str,
        token: str,
        bucket: str,
        org: Optional[str] = None,
        org_id: Optional[str] = None,
        timeout_s: int = 30,
        request_retries: int = 3,
        retry_sleep_s: float = 5.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.bucket = bucket
        self.org = org
        self.org_id = org_id
        self.timeout_s = timeout_s
        self.request_retries = max(1, int(request_retries))
        self.retry_sleep_s = max(0.0, float(retry_sleep_s))
        self._client = InfluxDBClient(
            url=self.base_url,
            token=self.token,
            org=self.org or self.org_id,
            timeout=self.timeout_s * 1000,
        )
        self._query_api = self._client.query_api()

    def _call_with_retries(self, operation, description: str):
        last_exc: Optional[BaseException] = None
        for attempt in range(1, self.request_retries + 1):
            try:
                return operation()
            except Exception as exc:
                last_exc = exc
                if attempt >= self.request_retries:
                    break
                sleep(self.retry_sleep_s * attempt)

        raise RuntimeError(
            f"InfluxDB operation failed after {self.request_retries} attempts: "
            f"{description}: {last_exc}"
        ) from last_exc

    def resolve_org_id(self) -> Optional[str]:
        if self.org_id:
            return self.org_id

        bucket = self._call_with_retries(
            lambda: self._client.buckets_api().find_bucket_by_name(self.bucket),
            f"resolve org for bucket {self.bucket}",
        )
        if bucket is None:
            raise RuntimeError(f"Bucket not found: {self.bucket}")
        self.org_id = getattr(bucket, "org_id", None)
        return self.org_id

    def _org_identifier(self) -> str:
        org = self.org or self.org_id or self.resolve_org_id()
        if not org:
            raise RuntimeError(f"Could not resolve organization for bucket: {self.bucket}")
        return org

    def _query_csv(self, flux: str) -> pd.DataFrame:
        result = self._call_with_retries(
            lambda: self._query_api.query_data_frame(
                query=flux,
                org=self._org_identifier(),
            ),
            "query data frame",
        )
        if isinstance(result, list):
            frames = [frame for frame in result if isinstance(frame, pd.DataFrame)]
        else:
            frames = [result if isinstance(result, pd.DataFrame) else pd.DataFrame(result)]
        df = _coalesce_influx_query_frames(frames)
        if df.empty:
            raise RuntimeError("Influx query returned no rows.")
        return df

    def write_line_protocol(self, body: str, precision: str = "s") -> None:
        raise RuntimeError("Equipment publishing is disabled in the group assistant.")

    def close(self) -> None:
        self._client.close()

    def read_bacnet_points(
        self,
        history_hours: int,
        window_minutes: int,
        measurement: str,
        object_names: List[str],
        point_source: str = DEFAULT_POINT_SOURCE,
        object_tag: str = DEFAULT_OBJECT_TAG,
        value_field: str = DEFAULT_VALUE_FIELD,
    ) -> pd.DataFrame:
        return self._read_bacnet_points_range(
            range_clause=f"start: -{history_hours}h",
            window_minutes=window_minutes,
            measurement=measurement,
            object_names=object_names,
            point_source=point_source,
            object_tag=object_tag,
            value_field=value_field,
            aggregate_fn="last",
            align_to_window_start=False,
        )

    def read_bacnet_points_between(
        self,
        start_utc: Any,
        end_utc: Any,
        window_minutes: int,
        measurement: str,
        object_names: List[str],
        point_source: str = DEFAULT_POINT_SOURCE,
        object_tag: str = DEFAULT_OBJECT_TAG,
        value_field: str = DEFAULT_VALUE_FIELD,
        aggregate_fn: str = "last",
    ) -> pd.DataFrame:
        """Read an explicit half-open UTC window without changing online reads."""
        start = pd.Timestamp(start_utc)
        end = pd.Timestamp(end_utc)
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start_utc and end_utc must be timezone-aware")
        start = start.tz_convert("UTC")
        end = end.tz_convert("UTC")
        if start >= end:
            raise ValueError("start_utc must be before end_utc")

        def flux_timestamp(value: pd.Timestamp) -> str:
            return value.isoformat().replace("+00:00", "Z")

        return self._read_bacnet_points_range(
            range_clause=(
                f'start: time(v: "{flux_timestamp(start)}"), '
                f'stop: time(v: "{flux_timestamp(end)}")'
            ),
            window_minutes=window_minutes,
            measurement=measurement,
            object_names=object_names,
            point_source=point_source,
            object_tag=object_tag,
            value_field=value_field,
            aggregate_fn=aggregate_fn,
            align_to_window_start=True,
        )

    def _read_bacnet_points_range(
        self,
        *,
        range_clause: str,
        window_minutes: int,
        measurement: str,
        object_names: List[str],
        point_source: str,
        object_tag: str,
        value_field: str,
        aggregate_fn: str,
        align_to_window_start: bool,
    ) -> pd.DataFrame:
        if not isinstance(window_minutes, int) or isinstance(window_minutes, bool) or window_minutes <= 0:
            raise ValueError("window_minutes must be a positive integer")
        if point_source not in {"field", "tag"}:
            raise ValueError("point_source must be 'field' or 'tag'")
        object_tag = _validate_flux_identifier(object_tag, "object_tag")
        if aggregate_fn not in FLUX_AGGREGATE_FUNCTIONS:
            raise ValueError(f"aggregate_fn must be one of {sorted(FLUX_AGGREGATE_FUNCTIONS)}")
        if not isinstance(object_names, (list, tuple)) or not object_names:
            raise ValueError("object_names must be a non-empty list of point names")
        if any(not isinstance(name, str) or not name.strip() for name in object_names):
            raise ValueError("object_names must contain only non-empty strings")
        bucket_literal = _flux_string_literal(self.bucket)
        measurement_literal = _flux_string_literal(measurement)
        value_field_literal = _flux_string_literal(value_field)
        object_tag_literal = _flux_string_literal(object_tag)
        time_source_clause = ', timeSrc: "_start"' if align_to_window_start else ""

        def build_flux(names: List[str]) -> str:
            quoted_names = json.dumps(names, ensure_ascii=False)
            if point_source == "field":
                field_filter = " or ".join("r._field == " + _flux_string_literal(name) for name in names)
                return f"""
from(bucket: {bucket_literal})
  |> range({range_clause})
  |> filter(fn: (r) => r._measurement == {measurement_literal})
  |> filter(fn: (r) => {field_filter})
  |> aggregateWindow(every: {window_minutes}m, fn: {aggregate_fn}, createEmpty: false{time_source_clause})
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
            flux = f"""
from(bucket: {bucket_literal})
  |> range({range_clause})
  |> filter(fn: (r) => r._measurement == {measurement_literal})
  |> filter(fn: (r) => r._field == {value_field_literal})
  |> filter(fn: (r) => exists r.{object_tag})
  |> filter(fn: (r) => contains(value: r.{object_tag}, set: {quoted_names}))
  |> aggregateWindow(every: {window_minutes}m, fn: {aggregate_fn}, createEmpty: false{time_source_clause})
  |> keep(columns: ["_time", {object_tag_literal}, "_value"])
  |> pivot(rowKey: ["_time"], columnKey: [{object_tag_literal}], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
            return flux

        def clean_query_df(df: pd.DataFrame) -> pd.DataFrame:
            drop_cols = [
                c
                for c in df.columns
                if c in {"result", "table"} or str(c).startswith("Unnamed:")
            ]
            work = df.drop(columns=drop_cols)
            return work.loc[:, ~work.columns.duplicated()].copy()

        chunk_size = 20
        unique_names = sorted(set(object_names))
        chunks = [
            unique_names[i : i + chunk_size]
            for i in range(0, len(unique_names), chunk_size)
        ]

        merged: Optional[pd.DataFrame] = None
        for names in chunks:
            df = clean_query_df(self._query_csv(build_flux(names)))
            if merged is None:
                merged = df
            else:
                merged = pd.merge(
                    merged,
                    df,
                    on="_time",
                    how="outer",
                    validate="one_to_one",
                )

        if merged is None or merged.empty:
            raise RuntimeError("Influx query returned no rows.")
        return merged.sort_values("_time").reset_index(drop=True)

def normalize_history(df: pd.DataFrame) -> pd.DataFrame:
    work = df.copy()
    for col in ["result", "table"]:
        if col in work.columns:
            work = work.drop(columns=col)
    if "_time" in work.columns and "datetime_utc" not in work.columns:
        work["datetime_utc"] = work["_time"]
    if "ts" not in work.columns:
        work["ts"] = (
            pd.to_datetime(work["datetime_utc"], utc=True, format="ISO8601").dt.as_unit("s").astype("int64")
        )
    work = work.sort_values("ts").reset_index(drop=True)
    value_cols = [
        col for col in work.columns
        if col not in {"_time", "datetime_utc", "ts"}
    ]
    # Influx points do not arrive at exactly the same second. Carry the latest
    # known value forward so the most recent temperature row does not lose the
    # most recent total-load row.
    if value_cols:
        work[value_cols] = work[value_cols].ffill()
    work = work.drop_duplicates(subset=["ts"], keep="last").reset_index(drop=True)
    return work


def _num(row: pd.Series, name: str) -> Optional[float]:
    if name not in row.index:
        return None
    value = row.get(name)
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _boolish(row: pd.Series, name: str) -> int:
    if name not in row.index:
        return 0
    value = row.get(name)
    if value is None:
        return 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"active", "true", "on", "yes", "running"}:
            return 1
        if text in {"inactive", "false", "off", "no", "stopped"}:
            return 0
    try:
        if pd.isna(value):
            return 0
    except Exception:
        pass
    try:
        return int(float(value) != 0)
    except (TypeError, ValueError):
        return 0


def _has_point_value(row: pd.Series, name: str) -> bool:
    if name not in row.index:
        return False
    value = row.get(name)
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except Exception:
        pass
    return True


def _optional_boolish(row: pd.Series, name: str) -> Optional[int]:
    if not _has_point_value(row, name):
        return None
    return _boolish(row, name)


def _mean_available(row: pd.Series, names: List[str]) -> Optional[float]:
    values = [_num(row, name) for name in names]
    values = [v for v in values if v is not None]
    if not values:
        return None
    return float(sum(values) / len(values))


def _max_available(row: pd.Series, names: List[str]) -> Optional[float]:
    values = [_num(row, name) for name in names]
    values = [v for v in values if v is not None]
    if not values:
        return None
    return float(max(values))


def _any_active(row: pd.Series, names: List[str]) -> int:
    return int(any(_boolish(row, name) == 1 for name in names))


def _first_available(row: pd.Series, names: List[str]) -> Optional[float]:
    for name in names:
        value = _num(row, name)
        if value is not None:
            return value
    return None


def _first_positive_available(row: pd.Series, names: List[str]) -> Optional[float]:
    for name in names:
        value = _num(row, name)
        if value is not None and value > 0:
            return value
    return None


def _sum_available(row: pd.Series, names: List[str]) -> Optional[float]:
    values = [_num(row, name) for name in names]
    values = [v for v in values if v is not None]
    if not values:
        return None
    return float(sum(values))


def _chiller_on_from_status_and_kw(
    status_value: int,
    kw_value: Optional[float],
) -> int:
    return int(
        status_value == 1
        or (kw_value is not None and kw_value > CHILLER_ON_KW_THRESHOLD)
    )


def _format_line_protocol(
    measurement: str,
    tags: Dict[str, Any],
    fields: Dict[str, Any],
    ts: int,
) -> str:
    tag_str = ",".join(f"{_escape_lp_key(k)}={_escape_lp_key(v)}" for k, v in tags.items())
    field_parts: List[str] = []
    for key, value in fields.items():
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except Exception:
            pass

        escaped_key = _escape_lp_key(key)
        if isinstance(value, bool):
            field_parts.append(f"{escaped_key}={'true' if value else 'false'}")
        elif isinstance(value, int):
            field_parts.append(f"{escaped_key}={value}i")
        elif isinstance(value, float):
            field_parts.append(f"{escaped_key}={value}")
        else:
            field_parts.append(f'{escaped_key}="{_escape_lp_string(value)}"')

    if not field_parts:
        raise ValueError(f"No fields available for measurement {measurement}")

    return f"{_escape_lp_key(measurement)},{tag_str} {','.join(field_parts)} {ts}"


def _escape_lp_key(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def _escape_lp_string(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _parse_chiller_sequence(sequence: str) -> Dict[str, int]:
    text = str(sequence).strip()
    if len(text) != len(CHILLERS) or sorted(text) != ["1", "2", "3", "4"]:
        raise ValueError(f"Invalid chiller sequence {sequence!r}; expected a permutation like 1243")
    return {chiller: int(text[idx]) for idx, chiller in enumerate(CHILLERS)}


def _sequence_for_target_on(
    target_on: Dict[str, int],
    current_sequence: Dict[str, int],
) -> Dict[str, int]:
    active = [chiller for chiller in CHILLERS if int(target_on.get(chiller, 0)) == 1]
    inactive = [
        chiller
        for chiller in sorted(CHILLERS, key=lambda name: current_sequence.get(name, 99))
        if chiller not in active
    ]
    ordered = active + inactive
    return {chiller: idx + 1 for idx, chiller in enumerate(ordered)}


def _sequence_for_add_before_stop(
    current_on: Dict[str, int],
    start_list: List[str],
    current_sequence: Dict[str, int],
) -> Dict[str, int]:
    current_active = [
        chiller
        for chiller in sorted(CHILLERS, key=lambda name: current_sequence.get(name, 99))
        if int(current_on.get(chiller, 0)) == 1
    ]
    starting = [
        chiller
        for chiller in sorted(start_list, key=lambda name: current_sequence.get(name, 99))
        if chiller not in current_active
    ]
    inactive = [
        chiller
        for chiller in sorted(CHILLERS, key=lambda name: current_sequence.get(name, 99))
        if chiller not in current_active and chiller not in starting
    ]
    ordered = current_active + starting + inactive
    return {chiller: idx + 1 for idx, chiller in enumerate(ordered)}


def _sequence_fields(sequence: Dict[str, int]) -> Dict[str, int]:
    return {f"{chiller.lower()} no": int(sequence[chiller]) for chiller in CHILLERS}


def build_simulate_test_publish_lines(
    measurement: str,
    sensors,
    cmd,
    target_on: Optional[Dict[str, int]] = None,
    current_sequence: str = DEFAULT_SIMULATE_TEST_CURRENT_SEQUENCE,
    publish_ts: Optional[int] = None,
    pending_chiller_start: Optional[List[str]] = None,
    sequence_demand_gap_s: int = DEFAULT_SEQUENCE_DEMAND_GAP_S,
    stop_start_gap_s: int = DEFAULT_STOP_START_GAP_S,
) -> List[str]:
    ts = int(publish_ts if publish_ts is not None else sensors.ts)
    current_on = {
        chiller: int(state)
        for chiller, state in display_actual_on_map(sensors.chiller_on).items()
        if chiller in CHILLERS
    }
    for chiller in CHILLERS:
        current_on.setdefault(chiller, 0)
    if target_on is not None:
        target_map = {chiller: int(target_on.get(chiller, 0)) for chiller in CHILLERS}
        stop_list = [
            chiller
            for chiller in CHILLERS
            if current_on[chiller] == 1 and target_map[chiller] == 0
        ]
        start_list = [
            chiller
            for chiller in CHILLERS
            if current_on[chiller] == 0 and target_map[chiller] == 1
        ]
    else:
        stop_list = [chiller for chiller in getattr(cmd, "chiller_stop", []) if chiller in CHILLERS]
        start_list: List[str] = []
        for chiller in list(getattr(cmd, "chiller_start", [])) + list(pending_chiller_start or []):
            if chiller in CHILLERS and chiller not in start_list:
                start_list.append(chiller)

    if not stop_list and not start_list:
        return []

    current_sequence_map = _parse_chiller_sequence(current_sequence)
    tags_base = {
        "source": "codex_online_control",
        "controller": "chiller_fake_publish",
    }

    def line(phase: str, fields: Dict[str, Any], line_ts: int) -> str:
        tags = dict(tags_base)
        tags["phase"] = phase
        payload = {"data_ts": int(sensors.ts)}
        payload.update(fields)
        return _format_line_protocol(measurement, tags, payload, int(line_ts))

    lines: List[str] = []
    if start_list:
        add_first_on = dict(current_on)
        for chiller in start_list:
            add_first_on[chiller] = 1

        final_on = dict(add_first_on)
        for chiller in stop_list:
            final_on[chiller] = 0

        start_sequence = _sequence_for_add_before_stop(current_on, start_list, current_sequence_map)
        lines.append(line("start_sequence", _sequence_fields(start_sequence), ts))
        lines.append(
            line(
                "start_demand",
                {"demand no": int(sum(add_first_on.values()))},
                ts + int(sequence_demand_gap_s),
            )
        )

        if stop_list:
            final_sequence = _sequence_for_target_on(final_on, current_sequence_map)
            stop_ts = ts + int(stop_start_gap_s)
            lines.append(line("stop_sequence", _sequence_fields(final_sequence), stop_ts))
            lines.append(
                line(
                    "stop_demand",
                    {"demand no": int(sum(final_on.values()))},
                    stop_ts + int(sequence_demand_gap_s),
                )
            )
    elif stop_list:
        after_stop_on = {
            chiller: int(current_on[chiller] == 1 and chiller not in stop_list)
            for chiller in CHILLERS
        }
        lines.append(
            line(
                "stop_sequence",
                _sequence_fields(current_sequence_map),
                ts,
            )
        )
        lines.append(
            line(
                "stop_demand",
                {"demand no": int(sum(after_stop_on.values()))},
                ts + int(sequence_demand_gap_s),
            )
        )

    return lines


def build_simulate_test_publish_batches(
    measurement: str,
    sensors,
    cmd,
    target_on: Optional[Dict[str, int]] = None,
    current_sequence: str = DEFAULT_SIMULATE_TEST_CURRENT_SEQUENCE,
    publish_ts: Optional[int] = None,
    pending_chiller_start: Optional[List[str]] = None,
    sequence_demand_gap_s: int = DEFAULT_SEQUENCE_DEMAND_GAP_S,
    stop_start_gap_s: int = DEFAULT_STOP_START_GAP_S,
) -> List[Dict[str, Any]]:
    lines = build_simulate_test_publish_lines(
        measurement=measurement,
        sensors=sensors,
        cmd=cmd,
        target_on=target_on,
        current_sequence=current_sequence,
        publish_ts=publish_ts,
        pending_chiller_start=pending_chiller_start,
        sequence_demand_gap_s=sequence_demand_gap_s,
        stop_start_gap_s=stop_start_gap_s,
    )
    if len(lines) <= 2:
        return [{"delay_s": 0, "lines": lines}] if lines else []
    return [
        {"delay_s": 0, "lines": lines[:2]},
        {"delay_s": int(stop_start_gap_s), "lines": lines[2:]},
    ]


def build_control_target_simulate_test_publish_batches(
    measurement: str,
    sensors,
    cmd,
    execution_target_on: Dict[str, int],
    advisory_recommended_on: Optional[Dict[str, int]] = None,
    current_sequence: str = DEFAULT_SIMULATE_TEST_CURRENT_SEQUENCE,
    publish_ts: Optional[int] = None,
    pending_chiller_start: Optional[List[str]] = None,
    sequence_demand_gap_s: int = DEFAULT_SEQUENCE_DEMAND_GAP_S,
    stop_start_gap_s: int = DEFAULT_STOP_START_GAP_S,
) -> List[Dict[str, Any]]:
    has_control_stage_action = bool(
        list(getattr(cmd, "chiller_start", []) or [])
        or list(getattr(cmd, "chiller_stop", []) or [])
        or list(pending_chiller_start or [])
    )
    publish_target_on = (
        advisory_recommended_on
        if has_control_stage_action and advisory_recommended_on is not None
        else execution_target_on
    )
    return build_simulate_test_publish_batches(
        measurement=measurement,
        sensors=sensors,
        cmd=cmd,
        target_on=publish_target_on,
        current_sequence=current_sequence,
        publish_ts=publish_ts,
        pending_chiller_start=pending_chiller_start,
        sequence_demand_gap_s=sequence_demand_gap_s,
        stop_start_gap_s=stop_start_gap_s,
    )


def build_command_publish_line(
    measurement: str,
    sensors,
    cmd,
    latest_row: pd.Series,
    publish_ts: Optional[int] = None,
) -> str:
    ts = int(publish_ts if publish_ts is not None else sensors.ts)
    control_chiller_on = display_actual_on_map(sensors.chiller_on)
    n_on_measured = sum(int(control_chiller_on.get(chiller, 0)) for chiller in CHILLERS)
    target_on = {
        chiller: int(
            control_chiller_on.get(chiller, 0)
            - int(chiller in cmd.chiller_stop)
            + int(chiller in cmd.chiller_start)
        )
        for chiller in CHILLERS
    }
    aux_fields = build_auxiliary_publish_fields(
        sensors=sensors,
        target_on=target_on,
        latest_row=latest_row,
    )

    tags = {
        "source": "codex_online_control",
        "controller": "chiller",
    }
    fields: Dict[str, Any] = {
        "data_ts": int(sensors.ts),
        "publish_ts": int(time()),
        "load_kw": sensors.load_kw if sensors.load_kw is not None else 0.0,
        "chws_c": sensors.chws_c if sensors.chws_c is not None else 0.0,
        "chwr_c": sensors.chwr_c if sensors.chwr_c is not None else 0.0,
        "n_on_measured": int(n_on_measured),
        "n_start_cmd": int(len(cmd.chiller_start)),
        "n_stop_cmd": int(len(cmd.chiller_stop)),
        "start_list": ",".join(cmd.chiller_start),
        "stop_list": ",".join(cmd.chiller_stop),
        "notes": " | ".join(cmd.notes),
    }
    fields.update(aux_fields)

    for chiller in CHILLERS:
        fields[f"{chiller}_on"] = int(control_chiller_on.get(chiller, 0))
        fields[f"{chiller}_start_cmd"] = int(chiller in cmd.chiller_start)
        fields[f"{chiller}_stop_cmd"] = int(chiller in cmd.chiller_stop)
        fields[f"{chiller}_target_on"] = int(target_on[chiller])
        fields[f"{chiller.lower()}_state"] = int(target_on[chiller])

        kw_value = latest_row.get(f"{chiller}_kw") if f"{chiller}_kw" in latest_row.index else None
        try:
            if kw_value is not None and not pd.isna(kw_value):
                fields[f"{chiller}_kw"] = float(kw_value)
        except Exception:
            pass

    return _format_line_protocol(measurement, tags, fields, ts)


def build_auxiliary_publish_fields(
    sensors,
    target_on: Dict[str, int],
    latest_row: Optional[pd.Series] = None,
) -> Dict[str, Any]:
    n_target_on = int(sum(target_on.values()))
    ct_target_n = min(4, max(0, n_target_on))
    cwp_target_n = min(6, max(0, n_target_on))

    dp_stage = min(max(n_target_on, 1), 4)
    dp_sp1 = CHWP_DPST1_SP_TABLE_KPA.get(dp_stage, CHWP_DPST1_SP_TABLE_KPA[4])
    dp_sp2 = CHWP_DPST2_SP_TABLE_KPA.get(dp_stage, CHWP_DPST2_SP_TABLE_KPA[4])

    fields: Dict[str, Any] = {
        "ct_target_n": ct_target_n,
        "cwp_target_n": cwp_target_n,
        "chwp_target_n": int(2 if n_target_on > 0 else 0),
        "chwp_dpst1": float(dp_sp1),
        "chwp_dpst2": float(dp_sp2),
    }

    fields.update(_build_ct_fan_fields(target_on))

    chwp_states = {idx: 0 for idx in range(1, 7)}
    if n_target_on > 0:
        loop_a = _select_chwp_loop_pump(latest_row, [1, 2, 3], default_idx=1)
        loop_b = _select_chwp_loop_pump(latest_row, [4, 5, 6], default_idx=4)
        chwp_states[loop_a] = 1
        chwp_states[loop_b] = 1

    for idx in range(1, 7):
        fields[f"cwp{idx}_state"] = int(idx <= cwp_target_n)
        fields[f"chwp{idx}_state"] = int(chwp_states[idx])

    return fields


def _build_ct_fan_fields(
    target_on: Dict[str, int],
) -> Dict[str, Any]:
    """
    Publish cooling tower fan on/off commands.

    CT1-3 use two fan on/off points:
      stage 0 -> Fan1=0, Fan2=0
      stage 1 -> Fan1=1, Fan2=0
      stage 2 -> Fan1=1, Fan2=1

    CT4 uses low/high speed points:
      stage 0 -> Low=0, High=0
      stage 1 -> Low=1, High=0
      stage 2 -> Low=0, High=1

    Tower staging follows the target chiller combination:
      one large chiller -> one tower at stage 2
      one large + one small -> first tower at stage 2, second tower at stage 1
      two large chillers -> two towers at stage 2
    """
    large_on = sum(int(target_on.get(chiller, 0)) for chiller in ["WCC1", "WCC2", "WCC3"])
    small_on = int(target_on.get("WCC4", 0))

    fields: Dict[str, Any] = {
        "ct_large_chiller_n": int(large_on),
        "ct_small_chiller_n": int(small_on),
    }
    tower_stage = {idx: 0 for idx in range(1, 5)}

    if large_on <= 0 and small_on <= 0:
        fields["ct_stage_reason"] = "no_chiller"
    elif large_on == 1 and small_on == 0:
        tower_stage[1] = 2
        fields["ct_stage_reason"] = "one_large"
    elif large_on == 1 and small_on >= 1:
        tower_stage[1] = 2
        tower_stage[2] = 1
        fields["ct_stage_reason"] = "one_large_one_small"
    elif large_on >= 2:
        tower_stage[1] = 2
        tower_stage[2] = 2
        fields["ct_stage_reason"] = "two_or_more_large"
    elif large_on == 0 and small_on >= 1:
        tower_stage[1] = 1
        fields["ct_stage_reason"] = "small_only"

    for idx in range(1, 4):
        stage = tower_stage[idx]
        fields[f"ct{idx}_fan1_state"] = int(stage >= 1)
        fields[f"ct{idx}_fan2_state"] = int(stage >= 2)

    ct4_stage = tower_stage[4]
    fields["ct4_low_speed_state"] = int(ct4_stage == 1)
    fields["ct4_high_speed_state"] = int(ct4_stage >= 2)

    return fields


def _select_chwp_loop_pump(
    latest_row: Optional[pd.Series],
    indices: List[int],
    default_idx: int,
) -> int:
    if latest_row is None:
        return default_idx

    for idx in indices:
        if _boolish(latest_row, f"SCHWP{idx}_on") == 1:
            return idx
    return default_idx


def build_prediction_publish_line(
    measurement: str,
    sensors,
    prediction_source: str,
    publish_ts: Optional[int] = None,
) -> Optional[str]:
    if not sensors.load_pred_seq_kw:
        return None

    ts = int(publish_ts if publish_ts is not None else sensors.ts)
    pred_seq = list(sensors.load_pred_seq_kw)
    dt_s = int(sensors.load_pred_dt_s or 900)

    tags = {
        "source": "codex_online_control",
        "model": prediction_source,
    }
    fields: Dict[str, Any] = {
        "data_ts": int(sensors.ts),
        "publish_ts": int(time()),
        "current_load_kw": float(sensors.load_kw if sensors.load_kw is not None else 0.0),
        "pred_dt_s": dt_s,
        "pred_t15_kw": float(pred_seq[0]) if len(pred_seq) > 0 else 0.0,
        "pred_t30_kw": float(pred_seq[1]) if len(pred_seq) > 1 else float(pred_seq[-1]),
        "pred_t45_kw": float(pred_seq[2]) if len(pred_seq) > 2 else float(pred_seq[-1]),
        "pred_t60_kw": float(pred_seq[3]) if len(pred_seq) > 3 else float(pred_seq[-1]),
    }

    return _format_line_protocol(measurement, tags, fields, ts)


def build_sequence_recommendation_publish_line(
    measurement: str,
    sensors,
    target_on: Dict[str, int],
    publish_ts: Optional[int] = None,
) -> str:
    ts = int(publish_ts if publish_ts is not None else sensors.ts)
    raw_actual_on = {
        chiller: int(sensors.chiller_on.get(chiller, 0))
        for chiller in CHILLERS
    }
    actual_on = display_actual_on_map(raw_actual_on)

    tags = {
        "source": "codex_online_control",
        "controller": "chiller_sequence",
    }
    fields: Dict[str, Any] = {
        "data_ts": int(sensors.ts),
        "publish_ts": int(time()),
        "recommended_chillers": ",".join(_units_on_from_map(target_on)),
        "actual_chillers": ",".join(_units_on_from_map(actual_on)),
    }
    for chiller in CHILLERS:
        fields[f"{chiller}_recommended"] = int(target_on.get(chiller, 0))

    return _format_line_protocol(measurement, tags, fields, ts)


def build_chws_sp_publish_line(
    measurement: str,
    sensors,
    cmd,
    field_sp_info: Dict[str, Any],
    publish_ts: Optional[int] = None,
) -> str:
    ts = int(publish_ts if publish_ts is not None else sensors.ts)
    field_sp = field_sp_info.get("field_chws_sp_c")
    recommended_sp = cmd.chws_sp_c
    delta_sp = None
    if field_sp is not None and recommended_sp is not None:
        delta_sp = float(recommended_sp) - float(field_sp)

    tags = {
        "source": "codex_online_control",
        "controller": "chws_sp",
    }
    fields: Dict[str, Any] = {
        "data_ts": int(sensors.ts),
        "publish_ts": int(time()),
        "field_chws_sp_c": float(field_sp) if field_sp is not None else None,
        "recommended_chws_sp_c": float(recommended_sp) if recommended_sp is not None else None,
        "chws_sp_delta_c": float(delta_sp) if delta_sp is not None else None,
        "last_recommended_chws_sp_c": field_sp_info.get("last_recommended_chws_sp_c"),
        "field_chws_sp_loop_min_c": field_sp_info.get("field_chws_sp_loop_min_c"),
        "field_chws_sp_loop_max_c": field_sp_info.get("field_chws_sp_loop_max_c"),
        "field_chws_sp_loop_median_c": field_sp_info.get("field_chws_sp_loop_median_c"),
        "field_chws_sp_plant_chws_c": field_sp_info.get("field_chws_sp_plant_chws_c"),
        "field_chws_sp_representative_supply_c": field_sp_info.get("field_chws_sp_representative_supply_c"),
        "field_chws_sp_expected_loop_min_c": field_sp_info.get("field_chws_sp_expected_loop_min_c"),
        "field_chws_sp_previous_expected_loop_c": field_sp_info.get("field_chws_sp_previous_expected_loop_c"),
        "field_chws_sp_lower_supply_limit_c": field_sp_info.get("field_chws_sp_lower_supply_limit_c"),
        "field_chws_sp_inferred_higher_sp_c": field_sp_info.get("field_chws_sp_inferred_higher_sp_c"),
        "field_chws_sp_inferred_lower_sp_c": field_sp_info.get("field_chws_sp_inferred_lower_sp_c"),
        "field_chws_sp_source": field_sp_info.get("field_chws_sp_source"),
        "field_chws_sp_changed": field_sp_info.get("field_chws_sp_changed"),
        "field_chws_sp_loop_offset_c": field_sp_info.get("field_chws_sp_loop_offset_c"),
        "field_chws_sp_confirm_low_tolerance_c": field_sp_info.get("field_chws_sp_confirm_low_tolerance_c"),
        "field_chws_sp_confirm_high_tolerance_c": field_sp_info.get("field_chws_sp_confirm_high_tolerance_c"),
        "field_chws_sp_confirm_blocked_by_stage_change": field_sp_info.get("field_chws_sp_confirm_blocked_by_stage_change"),
        "field_chws_sp_seconds_since_stage_change": field_sp_info.get("field_chws_sp_seconds_since_stage_change"),
        "field_chws_sp_confirm_block_after_stage_change_s": field_sp_info.get("field_chws_sp_confirm_block_after_stage_change_s"),
        "field_chws_sp_temperature_inference_enabled": field_sp_info.get("field_chws_sp_temperature_inference_enabled"),
        "field_chws_sp_inference_blocked_by_high_chwr": field_sp_info.get("field_chws_sp_inference_blocked_by_high_chwr"),
        "manual_field_chws_sp_c": field_sp_info.get("manual_field_chws_sp_c"),
        "manual_field_chws_sp_effective_c": field_sp_info.get("manual_field_chws_sp_effective_c"),
        "manual_field_chws_sp_applied": field_sp_info.get("manual_field_chws_sp_applied"),
        "manual_field_chws_sp_reason": field_sp_info.get("manual_field_chws_sp_reason"),
        "manual_field_chws_sp_config_mtime": field_sp_info.get("manual_field_chws_sp_config_mtime"),
        "chws_sp_action": getattr(cmd, "chws_sp_action", None)
        or field_sp_info.get("chws_sp_action"),
        "chws_c": sensors.chws_c,
        "chwr_c": sensors.chwr_c,
        "load_kw": sensors.load_kw,
        "notes": " | ".join(cmd.notes),
    }

    return _format_line_protocol(measurement, tags, fields, ts)


def command_requires_publish(sensors, cmd) -> bool:
    control_chiller_on = display_actual_on_map(sensors.chiller_on)
    for chiller in CHILLERS:
        current_on = int(control_chiller_on.get(chiller, 0))
        target_on = int(
            current_on
            - int(chiller in cmd.chiller_stop)
            + int(chiller in cmd.chiller_start)
        )
        if target_on != current_on:
            return True
    return False


def _parse_same_count_switch_units(notes: List[Any]) -> tuple[List[str], List[str]]:
    for note in notes:
        text = str(note)
        if "ChillerSwitch: same-count combo switch" not in text:
            continue
        match = re.search(r"start=(\[[^\]]*\]), stop=(\[[^\]]*\])", text)
        if not match:
            continue
        try:
            start_units = ast.literal_eval(match.group(1))
            stop_units = ast.literal_eval(match.group(2))
        except (SyntaxError, ValueError):
            continue
        if isinstance(start_units, list) and isinstance(stop_units, list):
            return [str(unit) for unit in start_units], [str(unit) for unit in stop_units]
    return [], []


def _parse_recommended_combo_hold_units(notes: List[Any]) -> List[str]:
    for note in notes:
        text = str(note)
        if "Gate: recommended_combo_hold keep=" not in text:
            continue
        match = re.search(r"keep=(\[[^\]]*\])", text)
        if not match:
            continue
        try:
            keep_units = ast.literal_eval(match.group(1))
        except (SyntaxError, ValueError):
            continue
        if isinstance(keep_units, list):
            return [str(unit) for unit in keep_units]
    return []


def build_recommended_on_map(
    sensors,
    cmd,
    state,
    execution_target_on: Dict[str, int],
) -> Dict[str, int]:
    recommended_on = dict(execution_target_on)
    notes = list(getattr(cmd, "notes", []) or [])
    held_units = _parse_recommended_combo_hold_units(notes)
    if held_units:
        held_set = set(held_units)
        return {chiller: int(chiller in held_set) for chiller in CHILLERS}

    is_same_count_switch = any("same-count switch" in str(note) for note in notes)
    switch_start, switch_stop = _parse_same_count_switch_units(notes)

    if is_same_count_switch and getattr(cmd, "chiller_stop", None):
        for chiller in switch_start or (getattr(state, "pending_chiller_start", []) or []):
            if chiller in recommended_on:
                recommended_on[chiller] = 1

    if is_same_count_switch and getattr(cmd, "chiller_start", None):
        for chiller in switch_stop or (getattr(state, "pending_chiller_stop", []) or []):
            if chiller in recommended_on:
                recommended_on[chiller] = 0

    return {chiller: int(recommended_on.get(chiller, 0)) for chiller in CHILLERS}


def _advisory_units_available(sensors, units: List[str]) -> bool:
    if not units:
        return False
    for chiller in units:
        if chiller not in CHILLERS:
            return False
        if int(sensors.chiller_available.get(chiller, 1)) != 1:
            return False
        if int(sensors.chiller_fault.get(chiller, 0)) == 1:
            return False
    return True


def _advisory_reference_sensors(sensors, units: List[str]):
    if not _advisory_units_available(sensors, units):
        return sensors
    unit_set = set(units)
    return replace(
        sensors,
        chiller_on={chiller: int(chiller in unit_set) for chiller in CHILLERS},
    )


def build_advisory_recommended_on_map(
    sensors,
    supervisor,
    state,
    *,
    update_state: bool = False,
) -> Dict[str, int]:
    hold_units = (
        list(getattr(state, "last_advisory_combo_units", []) or [])
        or list(getattr(state, "last_recommended_combo_units", []) or [])
    )
    decision_sensors = _advisory_reference_sensors(sensors, hold_units)
    intent = supervisor.chiller_seq.decide_count(decision_sensors, state.chiller_state)
    proposal = supervisor.chiller_seq.allocate(decision_sensors, state.chiller_state, intent.n_target)
    hold_ts = int(
        getattr(
            state,
            "last_advisory_combo_change_ts",
            getattr(state, "last_recommended_combo_change_ts", -1),
        )
        or -1
    )
    if not hold_units:
        hold_ts = -1
    hold_state = SimpleNamespace(
        last_recommended_combo_units=hold_units,
        last_recommended_combo_change_ts=hold_ts,
    )
    proposal = supervisor._apply_recommended_combo_hold(
        s=decision_sensors,
        st=hold_state,
        n_target=intent.n_target,
        proposal=proposal,
        notes=[],
    )
    proposed_units = supervisor._target_units_from_proposal(
        s=decision_sensors,
        start_units=list(getattr(proposal, "start", []) or []),
        stop_units=list(getattr(proposal, "stop", []) or []),
    )
    current_units = supervisor._current_units(decision_sensors)
    current_tier = supervisor._capacity_tier(current_units)
    proposed_tier = supervisor._capacity_tier(proposed_units)
    if current_tier == "large_small" and proposed_tier == "two_large":
        tier_notes: List[str] = []
        tier_state = SimpleNamespace(
            chiller_state=state.chiller_state,
            large_to_mixed_votes=getattr(state, "large_to_mixed_votes", 0),
        )
        if supervisor._capacity_tier_switch_blocked(
            s=decision_sensors,
            st=tier_state,
            start_units=list(getattr(proposal, "start", []) or []),
            stop_units=list(getattr(proposal, "stop", []) or []),
            notes=tier_notes,
        ):
            proposal = type(proposal)(start=[], stop=[])
            proposed_units = current_units

    def capacity_signature(units: set[str]) -> List[float]:
        return sorted(
            round(float(supervisor.chiller_seq.cfg.cap_kw.get(chiller, 0.0)), 3)
            for chiller in units
        )

    if (
        len(current_units) == int(intent.n_target)
        and proposed_units != current_units
        and capacity_signature(current_units) == capacity_signature(proposed_units)
        and supervisor._combo_hold_break_reason(decision_sensors, int(intent.n_target), current_units) is None
    ):
        proposal = type(proposal)(start=[], stop=[])

    units = supervisor._target_units_from_proposal(
        s=decision_sensors,
        start_units=list(getattr(proposal, "start", []) or []),
        stop_units=list(getattr(proposal, "stop", []) or []),
    )
    normalized = sorted(units)
    if update_state and normalized != sorted(getattr(state, "last_advisory_combo_units", []) or []):
        state.last_advisory_combo_units = normalized
        state.last_advisory_combo_change_ts = int(sensors.ts)

    return {chiller: int(chiller in units) for chiller in CHILLERS}


def build_effective_recommended_on_map(
    sensors,
    cmd,
    supervisor,
    state,
    execution_target_on: Dict[str, int],
    *,
    update_state: bool = False,
) -> Dict[str, int]:
    has_active_stage_command = bool(
        list(getattr(cmd, "chiller_start", []) or [])
        or list(getattr(cmd, "chiller_stop", []) or [])
    )
    if has_active_stage_command:
        recommended_on = build_recommended_on_map(
            sensors=sensors,
            cmd=cmd,
            state=state,
            execution_target_on=execution_target_on,
        )
        if update_state:
            normalized = sorted(_units_on_from_map(recommended_on))
            if normalized != sorted(getattr(state, "last_advisory_combo_units", []) or []):
                state.last_advisory_combo_units = normalized
                state.last_advisory_combo_change_ts = int(sensors.ts)
        return recommended_on

    confirmed_target_units = list(
        getattr(state, "confirmed_target_units", []) or []
    )
    has_confirmed_three_period_target = bool(
        getattr(supervisor.cfg, "three_period_staging_enabled", False)
        and confirmed_target_units
    )
    if has_confirmed_three_period_target:
        target_set = {
            chiller
            for chiller in confirmed_target_units
            if int(sensors.chiller_available.get(chiller, 1)) == 1
            and int(sensors.chiller_fault.get(chiller, 0)) == 0
        }
        recommended_on = {
            chiller: int(chiller in target_set)
            for chiller in CHILLERS
        }
        if update_state:
            normalized = sorted(target_set)
            state.confirmed_target_units = normalized
            if normalized != sorted(getattr(state, "last_advisory_combo_units", []) or []):
                state.last_advisory_combo_units = normalized
                state.last_advisory_combo_change_ts = int(sensors.ts)
        return recommended_on

    notes = [str(note) for note in (getattr(cmd, "notes", []) or [])]
    held_units = _parse_recommended_combo_hold_units(notes)
    blocked_same_count_switch = (
        any("same-count combo switch" in note for note in notes)
        and any("Gate: blocked capacity_tier_hysteresis" in note for note in notes)
        and not has_active_stage_command
        and not held_units
    )
    if blocked_same_count_switch:
        recommended_on = {
            chiller: int(execution_target_on.get(chiller, 0))
            for chiller in CHILLERS
        }
        if update_state:
            normalized = sorted(_units_on_from_map(recommended_on))
            if normalized != sorted(getattr(state, "last_advisory_combo_units", []) or []):
                state.last_advisory_combo_units = normalized
                state.last_advisory_combo_change_ts = int(sensors.ts)
        return recommended_on

    return build_advisory_recommended_on_map(
        sensors=sensors,
        supervisor=supervisor,
        state=state,
        update_state=update_state,
    )


def compute_chwr_slope_from_state(sensors, state) -> Optional[float]:
    last_chwr = getattr(state.chiller_state, "last_chwr_c", None)
    last_ts = getattr(state.chiller_state, "last_ts", None)
    if sensors.chwr_c is None or last_chwr is None or last_ts is None:
        return None

    dt = max(1, int(sensors.ts) - int(last_ts))
    return (float(sensors.chwr_c) - float(last_chwr)) / dt


def build_protection_log(sensors, state, cfg, cmd, notes: List[str]) -> Dict[str, Any]:
    slope = compute_chwr_slope_from_state(sensors, state)
    stage_down_blocked = any("stage_down_gated_chwr_rising" in note for note in notes)
    stage_up_gated = any(
        ("stage_up_gated_not_tight" in note)
        or ("stage_up_gated_chwr_not_rising" in note)
        or ("stage_up_comfort_lower_chws_sp_first" in note)
        for note in notes
    )

    return {
        "chwr_slope_c_per_s": slope,
        "chwr_slope_c_per_h": (slope * 3600.0) if slope is not None else None,
        "stage_up_tightness_slope_threshold_c_per_s": cfg.chwr_slope_up_c_per_s,
        "stage_down_block_threshold_c_per_s": cfg.chwr_slope_block_stage_down_c_per_s,
        "stage_down_block_enabled": cfg.block_stage_down_when_chwr_rising,
        "stage_down_blocked_by_chwr_rising": stage_down_blocked,
        "stage_up_gated_not_tight": stage_up_gated,
        "state_change_requested": command_requires_publish(sensors, cmd),
    }


def _units_on_from_map(state_map: Dict[str, Any]) -> List[str]:
    units: List[str] = []
    for name, state in state_map.items():
        try:
            if int(state) == 1:
                units.append(name)
        except (TypeError, ValueError):
            continue
    return units


def append_recommendation_history(
    history_path: str | Path,
    output: Dict[str, Any],
) -> None:
    command = output.get("command", {}) or {}
    recommended_on_map = command.get("recommended_on_map") or output.get("recommended_on_map") or {}
    target_on = recommended_on_map or command.get("target_on", {}) or {}
    chiller_on = display_actual_on_map(output.get("chiller_on", {}) or {})
    loops = output.get("loops", {}) or {}
    row = {
        "data_time_utc": output.get("data_time_utc"),
        "ts": output.get("ts"),
        "load_kw": output.get("load_kw"),
        "chws_c": output.get("chws_c"),
        "chwr_c": output.get("chwr_c"),
        "field_chws_sp_c": output.get("field_chws_sp_c"),
        "recommended_chws_sp_c": (command.get("chws_sp_c") or output.get("recommended_chws_sp_c")),
        "chws_sp_action": (command.get("chws_sp_action") or output.get("chws_sp_action")),
        "recommended_on": _units_on_from_map(target_on),
        "actual_on": _units_on_from_map(chiller_on),
        "recommended_on_map": target_on,
        "actual_on_map": chiller_on,
        "pump_rotation_advice": output.get("pump_rotation_advice"),
        "pump_rotation_status": output.get("pump_rotation_status"),
        "cwp_rotation_advice": output.get("cwp_rotation_advice"),
        "cwp_rotation_status": output.get("cwp_rotation_status"),
    }
    for loop_name, loop_values in loops.items():
        if not isinstance(loop_values, dict):
            continue
        row[f"{loop_name}_supply_c"] = loop_values.get("supply_c")
        row[f"{loop_name}_return_c"] = loop_values.get("return_c")

    history_file = Path(history_path)
    history_file.parent.mkdir(parents=True, exist_ok=True)
    with history_file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def record_shadow_capacity_for_online(
    *,
    supervisor,
    pre_step_state,
    sensors,
    live_command,
    runtime_dir: str | Path = DEFAULT_CAPACITY_SHADOW_RUNTIME_DIR,
    dt_s: int = 900,
):
    """Record a hypothetical comparison without returning any control command."""

    from capacity_shadow.comparison import record_shadow_capacity_comparison_nonfatal
    from capacity_shadow.store import CapacityShadowStore

    return record_shadow_capacity_comparison_nonfatal(
        supervisor=supervisor,
        state=pre_step_state,
        sensors=sensors,
        live_command=live_command,
        store=CapacityShadowStore(runtime_dir),
        dt_s=dt_s,
    )


def capture_shadow_pre_step_state_nonfatal(state):
    """Own a pre-step snapshot without making live control depend on copying."""

    try:
        return deepcopy(state)
    except Exception as exc:
        print(
            "capacity_shadow_snapshot: nonfatal failure "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


def build_loop_history(history_df: pd.DataFrame, hours: int = 12) -> List[Dict[str, Any]]:
    if history_df.empty:
        return []

    work = history_df.copy()
    if "datetime_utc" in work.columns:
        work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, errors="coerce")
    elif "ts" in work.columns:
        work["datetime_utc"] = pd.to_datetime(work["ts"], unit="s", utc=True, errors="coerce")
    else:
        return []

    work = work.dropna(subset=["datetime_utc"]).sort_values("datetime_utc")
    if work.empty:
        return []

    end_time = work["datetime_utc"].iloc[-1]
    start_time = end_time - pd.Timedelta(hours=hours)
    work = work[work["datetime_utc"] >= start_time]

    rows: List[Dict[str, Any]] = []
    for _, row in work.iterrows():
        item: Dict[str, Any] = {
            "datetime_utc": row["datetime_utc"].isoformat(),
        }
        for zone in ZONE_FLOW_POINTS:
            item[f"{zone}_supply_c"] = row.get(f"{zone}_supply_c")
            item[f"{zone}_return_c"] = row.get(f"{zone}_return_c")
        rows.append(item)
    return rows


def resolve_field_chws_sp(
    row: pd.Series,
    cfg: Any,
    previous_sp_c: Optional[float] = None,
    manual_sp_c: Optional[float] = None,
    initial_sp_c: Optional[float] = None,
    last_recommended_sp_c: Optional[float] = None,
    loop_offset_c: float = 0.5,
    confirm_low_tolerance_c: float = 0.25,
    confirm_high_tolerance_c: float = 0.75,
    last_stage_change_ts: Optional[int] = None,
    confirm_block_after_stage_change_s: int = 2 * 3600,
    enable_temperature_inference: bool = False,
) -> Dict[str, Any]:
    configured_sp = _num(row, "field_chws_sp_c")
    loop_supply_values = [
        _num(row, f"{zone}_supply_c")
        for zone in ZONE_FLOW_POINTS
    ]
    loop_supply_values = [value for value in loop_supply_values if value is not None]
    loop_min_c = min(loop_supply_values) if loop_supply_values else None
    loop_max_c = max(loop_supply_values) if loop_supply_values else None
    loop_median_c = None
    if loop_supply_values:
        sorted_loop_values = sorted(loop_supply_values)
        mid_idx = len(sorted_loop_values) // 2
        if len(sorted_loop_values) % 2:
            loop_median_c = float(sorted_loop_values[mid_idx])
        else:
            loop_median_c = float(
                (sorted_loop_values[mid_idx - 1] + sorted_loop_values[mid_idx]) / 2.0
            )
    plant_chws_c = _num(row, "chws_c")
    if plant_chws_c is None:
        plant_chws_c = _num(row, "chw_supply_c")
    chwr_c = _num(row, "chwr_c")
    if chwr_c is None:
        chwr_c = _num(row, "chw_return_c")

    representative_supply_values = [
        value for value in [loop_median_c, plant_chws_c]
        if value is not None
    ]
    representative_supply_c = (
        max(representative_supply_values)
        if representative_supply_values
        else loop_min_c
    )

    step = max(float(getattr(cfg, "chws_sp_step_c", 0.5)), 1e-6)
    sp_min = float(getattr(cfg, "chws_sp_min_c", 7.0))
    sp_max = float(getattr(cfg, "chws_sp_max_c", 9.0))

    def clip_and_round(value: float) -> float:
        rounded = round(float(value) / step) * step
        return round(min(max(rounded, sp_min), sp_max), 2)

    expected_loop_min_c = None
    if last_recommended_sp_c is not None:
        expected_loop_min_c = float(last_recommended_sp_c) + float(loop_offset_c)

    row_ts = _num(row, "ts")
    seconds_since_stage_change = None
    if row_ts is not None and last_stage_change_ts is not None and int(last_stage_change_ts) >= 0:
        seconds_since_stage_change = max(0.0, float(row_ts) - float(last_stage_change_ts))
    blocked_by_recent_stage_change = (
        seconds_since_stage_change is not None
        and seconds_since_stage_change <= float(confirm_block_after_stage_change_s)
    )
    blocked_by_high_chwr_for_inference = (
        chwr_c is not None
        and chwr_c >= float(getattr(cfg, "chws_sp_lower_chwr_min_c", 13.5))
    )

    inferred_higher_sp_c = None
    if (
        enable_temperature_inference
        and
        previous_sp_c is not None
        and representative_supply_c is not None
        and not blocked_by_recent_stage_change
        and not blocked_by_high_chwr_for_inference
    ):
        candidate_sp = clip_and_round(float(representative_supply_c) - float(loop_offset_c))
        if candidate_sp > float(previous_sp_c) + (step * 0.5) - 1e-9:
            inferred_higher_sp_c = candidate_sp

    previous_expected_loop_c = None
    lower_supply_limit_c = None
    inferred_lower_sp_c = None
    if previous_sp_c is not None:
        previous_expected_loop_c = float(previous_sp_c) + float(loop_offset_c)
        lower_supply_limit_c = previous_expected_loop_c - step

    if (
        enable_temperature_inference
        and
        previous_sp_c is not None
        and loop_median_c is not None
        and loop_max_c is not None
        and lower_supply_limit_c is not None
        and not blocked_by_recent_stage_change
    ):
        candidate_sp = clip_and_round(float(loop_median_c) - float(loop_offset_c))
        loops_clearly_below_previous = float(loop_max_c) <= float(lower_supply_limit_c) + 1e-9
        if (
            candidate_sp < float(previous_sp_c) - (step * 0.5) + 1e-9
            and loops_clearly_below_previous
        ):
            inferred_lower_sp_c = candidate_sp

    previous_recommendation_confirmed = (
        enable_temperature_inference
        and
        previous_sp_c is not None
        and last_recommended_sp_c is not None
        and representative_supply_c is not None
        and expected_loop_min_c is not None
        and not blocked_by_recent_stage_change
        and float(last_recommended_sp_c) > float(previous_sp_c)
        and abs(float(last_recommended_sp_c) - float(previous_sp_c)) >= (step * 0.5)
        and (expected_loop_min_c - float(confirm_low_tolerance_c))
        <= float(representative_supply_c)
        <= (expected_loop_min_c + float(confirm_high_tolerance_c))
    )

    if configured_sp is not None:
        field_sp_c = clip_and_round(configured_sp)
        source = "configured_point"
    elif previous_recommendation_confirmed:
        field_sp_c = clip_and_round(last_recommended_sp_c)
        source = "confirmed_previous_recommendation_by_supply_temperature"
    elif inferred_lower_sp_c is not None:
        field_sp_c = clip_and_round(inferred_lower_sp_c)
        source = "inferred_lower_field_sp_by_loop_supply"
    elif inferred_higher_sp_c is not None:
        field_sp_c = clip_and_round(inferred_higher_sp_c)
        source = "inferred_higher_field_sp_by_supply_temperature"
    elif manual_sp_c is not None:
        field_sp_c = clip_and_round(manual_sp_c)
        source = "manual_current_config"
    elif previous_sp_c is not None:
        field_sp_c = clip_and_round(previous_sp_c)
        source = "state_fallback"
    elif initial_sp_c is not None:
        field_sp_c = clip_and_round(initial_sp_c)
        source = "manual_initial_config"
    else:
        field_sp_c = None
        source = "unavailable"

    changed = None
    if (
        field_sp_c is not None
        and previous_sp_c is not None
        and source in {
            "configured_point",
            "manual_current_config",
            "confirmed_previous_recommendation_by_loop_supply",
            "confirmed_previous_recommendation_by_supply_temperature",
            "inferred_lower_field_sp_by_loop_supply",
            "inferred_higher_field_sp_by_supply_temperature",
        }
    ):
        changed = int(abs(float(field_sp_c) - float(previous_sp_c)) >= (step * 0.5))
    elif field_sp_c is not None and source in {"state_fallback", "manual_initial_config"}:
        changed = 0

    return {
        "field_chws_sp_c": field_sp_c,
        "field_chws_sp_source": source,
        "field_chws_sp_loop_min_c": loop_min_c,
        "field_chws_sp_loop_max_c": loop_max_c,
        "field_chws_sp_loop_median_c": loop_median_c,
        "field_chws_sp_plant_chws_c": plant_chws_c,
        "field_chws_sp_representative_supply_c": representative_supply_c,
        "field_chws_sp_expected_loop_min_c": expected_loop_min_c,
        "field_chws_sp_previous_expected_loop_c": previous_expected_loop_c,
        "field_chws_sp_lower_supply_limit_c": lower_supply_limit_c,
        "field_chws_sp_inferred_higher_sp_c": inferred_higher_sp_c,
        "field_chws_sp_inferred_lower_sp_c": inferred_lower_sp_c,
        "field_chws_sp_changed": changed,
        "last_recommended_chws_sp_c": last_recommended_sp_c,
        "field_chws_sp_loop_offset_c": float(loop_offset_c),
        "field_chws_sp_confirm_low_tolerance_c": float(confirm_low_tolerance_c),
        "field_chws_sp_confirm_high_tolerance_c": float(confirm_high_tolerance_c),
        "field_chws_sp_confirm_blocked_by_stage_change": int(blocked_by_recent_stage_change),
        "field_chws_sp_seconds_since_stage_change": seconds_since_stage_change,
        "field_chws_sp_confirm_block_after_stage_change_s": int(confirm_block_after_stage_change_s),
        "field_chws_sp_temperature_inference_enabled": int(bool(enable_temperature_inference)),
        "field_chws_sp_inference_blocked_by_high_chwr": int(blocked_by_high_chwr_for_inference),
    }


def bacnet_history_to_controller_df(df: pd.DataFrame) -> pd.DataFrame:
    return bacnet_history_to_controller_df_with_config(df, FIELD_CHWS_SP_POINTS)


def bacnet_history_to_controller_df_with_config(
    df: pd.DataFrame,
    field_chws_sp_points: Optional[List[str]] = None,
) -> pd.DataFrame:
    outputs: List[Dict[str, Any]] = []
    field_chws_sp_points = list(field_chws_sp_points or [])

    for _, row in df.iterrows():
        zone_loads: List[float] = []
        zone_sts: List[float] = []
        zone_dts: List[float] = []
        zone_flows: List[float] = []
        zone_supply_map: Dict[str, Optional[float]] = {}
        zone_return_map: Dict[str, Optional[float]] = {}

        for zone, flow_name in ZONE_FLOW_POINTS.items():
            flow = _num(row, flow_name)
            st = _num(row, ZONE_SUPPLY_TEMP_POINTS[zone])
            dt = _num(row, ZONE_DELTA_T_POINTS[zone])
            zone_supply_map[zone] = st
            zone_return_map[zone] = st + abs(dt) if st is not None and dt is not None else None

            if flow is not None and st is not None:
                zone_flows.append(flow)
                zone_sts.append(st)
            if dt is not None:
                zone_dts.append(abs(dt))
            if flow is not None and dt is not None:
                zone_loads.append(max(0.0, flow * abs(dt) * CHW_LOAD_KW_PER_LPS_C))

        flow_sum = sum(zone_flows)
        inferred_chws_c: Optional[float]
        if flow_sum > 0:
            inferred_chws_c = sum(f * t for f, t in zip(zone_flows, zone_sts)) / flow_sum
        elif zone_sts:
            inferred_chws_c = sum(zone_sts) / len(zone_sts)
        else:
            inferred_chws_c = None

        chws_c = _mean_available(row, CHW_SUPPLY_POINTS)
        if chws_c is None:
            chws_c = inferred_chws_c

        calculated_chwr = calculate_independent_chwr(
            guest_flow=_num(row, ZONE_FLOW_POINTS["guest"]),
            guest_supply_c=zone_supply_map.get("guest"),
            guest_delta_t_c=_num(row, ZONE_DELTA_T_POINTS["guest"]),
            hotel_flow=_num(row, ZONE_FLOW_POINTS["hotel"]),
            hotel_supply_c=zone_supply_map.get("hotel"),
            hotel_delta_t_c=_num(row, ZONE_DELTA_T_POINTS["hotel"]),
        )
        original_mrt_chwr_c = _first_available(row, CHW_RETURN_POINTS)
        chwr_c = original_mrt_chwr_c
        chwr_control_quality = "good" if chwr_c is not None else "unavailable"

        field_chws_sp_c = _first_available(row, field_chws_sp_points)

        primary_load_kw = _num(row, TOTAL_KW_POINTS[0])
        backup_load_kw = _first_positive_available(row, TOTAL_KW_POINTS[1:])
        direct_cooling_load_kw = sum(zone_loads) if zone_loads else None
        if direct_cooling_load_kw is not None:
            load_kw = direct_cooling_load_kw
            load_source = "direct_zone_flow_dt"
        elif primary_load_kw is not None and primary_load_kw > 0:
            load_kw = primary_load_kw
            load_source = "meter_total_kw_primary"
        elif backup_load_kw is not None:
            load_kw = backup_load_kw
            load_source = "meter_total_kw_backup"
        else:
            load_kw = primary_load_kw
            load_source = "meter_total_kw_primary_empty"

        out: Dict[str, Any] = {
            "datetime_utc": row.get("datetime_utc"),
            "ts": int(float(row["ts"])),
            "load_kw": load_kw,
            "load_source": load_source,
            "direct_cooling_load_kw": direct_cooling_load_kw,
            "direct_cooling_load_flow_unit": "L/s",
            "direct_cooling_load_kw_per_flow_dt": CHW_LOAD_KW_PER_LPS_C,
            "meter_total_load_kw": primary_load_kw,
            "backup_meter_total_load_kw": backup_load_kw,
            "chw_supply_c": chws_c,
            "chw_return_c": chwr_c,
            "chws_c": chws_c,
            "chwr_c": chwr_c,
            "chwr_control_quality": chwr_control_quality,
            "calculated_chwr_c": calculated_chwr.value_c,
            "calculated_chwr_quality": calculated_chwr.quality,
            "calculated_guest_return_c": calculated_chwr.guest_return_c,
            "calculated_hotel_return_c": calculated_chwr.hotel_return_c,
            "original_mrt_chwr_c": original_mrt_chwr_c,
            "field_chws_sp_c": field_chws_sp_c,
            "dp_chw_kpa": _max_available(row, SCHWP_DP_POINTS),
            "cws_supply_c": _mean_available(row, list(TOWER_SUPPLY_POINTS.values())),
            "cws_return_c": _mean_available(row, list(TOWER_RETURN_POINTS.values())),
            "CHWP_on": _any_active(row, CHWP_RUN_POINTS + CHWP_CMD_POINTS),
            "CWP_on": _any_active(row, CWP_RUN_POINTS + CWP_CMD_POINTS),
        }

        for idx in range(1, 7):
            out[f"SCHWP{idx}_on"] = _optional_boolish(
                row,
                SCHWP_RUN_STATUS_POINTS[idx],
            )
            out[f"SCHWP{idx}_fault"] = _ce_fault(row, SCHWP_FAULT_POINTS[idx])
            out[f"CWP{idx}_on"] = _optional_boolish(row, CWP_RUN_STATUS_POINTS[idx])
            out[f"CWP{idx}_fault"] = _ce_fault(row, CWP_FAULT_POINTS[idx])

        for zone in ZONE_FLOW_POINTS:
            out[f"{zone}_supply_c"] = zone_supply_map.get(zone)
            out[f"{zone}_return_c"] = zone_return_map.get(zone)

        pchwp_cmd_on_by_idx = {
            idx: _any_active(row, PCHWP_CMD_POINTS_BY_INDEX[idx])
            for idx in range(1, 7)
        }
        pchwp_actual_on_by_idx = {
            idx: _any_active(row, PCHWP_ACTUAL_POINTS_BY_INDEX[idx])
            for idx in range(1, 7)
        }
        pchwp_big_cmd_count = sum(pchwp_cmd_on_by_idx[idx] for idx in PCHWP_BIG_CMD_INDICES)
        pchwp_small_cmd_count = sum(pchwp_cmd_on_by_idx[idx] for idx in PCHWP_SMALL_CMD_INDICES)
        pchwp_big_count = sum(pchwp_actual_on_by_idx[idx] for idx in PCHWP_BIG_CMD_INDICES)
        pchwp_small_count = sum(pchwp_actual_on_by_idx[idx] for idx in PCHWP_SMALL_CMD_INDICES)
        pchwp_big_signal_available = any(
            point in row.index
            for idx in PCHWP_BIG_CMD_INDICES
            for point in PCHWP_ACTUAL_POINTS_BY_INDEX[idx]
        )
        pchwp_small_signal_available = any(
            point in row.index
            for idx in PCHWP_SMALL_CMD_INDICES
            for point in PCHWP_ACTUAL_POINTS_BY_INDEX[idx]
        )
        out["PCHWP_big_cmd_count"] = int(pchwp_big_cmd_count)
        out["PCHWP_small_cmd_count"] = int(pchwp_small_cmd_count)
        out["PCHWP_big_actual_count"] = int(pchwp_big_count)
        out["PCHWP_small_actual_count"] = int(pchwp_small_count)
        for idx, is_on in pchwp_cmd_on_by_idx.items():
            out[f"PCHWP{idx}_cmd_on"] = int(is_on)
            out[f"PCHWP{idx}_actual_on"] = int(pchwp_actual_on_by_idx[idx])

        base_chiller_on: Dict[str, int] = {}
        chiller_status_on_values: Dict[str, int] = {}
        chiller_kw_on_values: Dict[str, int] = {}
        chiller_valve_on_values: Dict[str, Optional[int]] = {}
        chiller_kw_values: Dict[str, Optional[float]] = {}
        for chiller, point in WCC_STATUS_POINTS.items():
            status_on = _boolish(row, point)
            valve_point = WCC_CHWS_VALVE_POINTS[chiller]
            valve_on = _boolish(row, valve_point) if _has_point_value(row, valve_point) else None
            kw_value = _sum_available(row, WCC_POWER_POINTS[chiller])
            kw_on = int(kw_value is not None and kw_value > CHILLER_ON_KW_THRESHOLD)
            base_chiller_on[chiller] = _chiller_on_from_status_and_kw(status_on, kw_value)
            chiller_status_on_values[chiller] = status_on
            chiller_kw_on_values[chiller] = kw_on
            chiller_valve_on_values[chiller] = valve_on
            chiller_kw_values[chiller] = kw_value

        big_chillers = ["WCC1", "WCC2", "WCC3"]
        if pchwp_big_signal_available:
            target_big_count = min(len(big_chillers), int(pchwp_big_count))
        else:
            target_big_count = sum(base_chiller_on.get(chiller, 0) for chiller in big_chillers)
            target_big_count = min(len(big_chillers), int(target_big_count))

        def big_chiller_sort_key(chiller: str) -> tuple[int, int, float]:
            return (
                int(chiller_status_on_values.get(chiller, 0)),
                int(chiller_kw_on_values.get(chiller, 0)),
                float(chiller_kw_values.get(chiller) or 0.0),
            )

        ranked_big_chillers = sorted(
            big_chillers,
            key=big_chiller_sort_key,
            reverse=True,
        )
        inferred_big_on = {
            chiller
            for chiller in ranked_big_chillers[:target_big_count]
            if target_big_count > 0
        }

        for chiller, point in WCC_STATUS_POINTS.items():
            valve_on = chiller_valve_on_values.get(chiller)
            if valve_on is not None:
                chiller_on = int(valve_on)
                on_source = "chws_valve"
            elif chiller in big_chillers:
                chiller_on = int(chiller in inferred_big_on)
                on_source = "status_kw_pchwp"
            else:
                small_signal_on = int(pchwp_small_count > 0) if pchwp_small_signal_available else 0
                chiller_on = int(base_chiller_on.get(chiller, 0) == 1 or small_signal_on)
                on_source = "status_kw_pchwp"

            out[f"{chiller}_on"] = chiller_on
            out[f"{chiller}_kw"] = chiller_kw_values[chiller]
            out[f"{chiller}_chws_valve_on"] = valve_on
            out[f"{chiller}_on_source"] = on_source
            out[f"{chiller}_status_on"] = int(chiller_status_on_values.get(chiller, 0))
            out[f"{chiller}_kw_on"] = int(chiller_kw_on_values.get(chiller, 0))
            out[f"{chiller}_status_kw_on"] = int(base_chiller_on.get(chiller, 0))
            out[f"{chiller}_pchwp_inferred_on"] = int(chiller_on == 1 and base_chiller_on.get(chiller, 0) == 0)
            out[f"{chiller}_fault"] = _ce_fault(row, WCC_FAULT_POINTS[chiller])
            out[f"{chiller}_available"] = _boolish(row, WCC_AUTO_POINTS[chiller])

        for tower in TOWERS:
            out[f"{tower}_on"] = _any_active(row, TOWER_FAN_STAGE_POINTS[tower])
            out[f"{tower}_fault"] = _ce_fault(row, TOWER_FAULT_POINTS[tower])
            out[f"{tower}_swt_c"] = _num(row, TOWER_SUPPLY_POINTS[tower])
            out[f"{tower}_rwt_c"] = _num(row, TOWER_RETURN_POINTS[tower])

        outputs.append(out)

    return pd.DataFrame(outputs)


def set_one_hour_mrt_chwr_reference(
    state: Any,
    history_df: pd.DataFrame,
    current_ts: int,
    tolerance_s: int = 30 * 60,
) -> None:
    """Set the CHWR trend anchor from MRT history about one hour earlier."""
    if history_df.empty or "ts" not in history_df.columns or "chwr_c" not in history_df.columns:
        state.chiller_state.last_chwr_c = None
        state.chiller_state.last_ts = None
        return

    work = history_df.copy()
    work["ts"] = pd.to_numeric(work["ts"], errors="coerce")
    work["chwr_c"] = pd.to_numeric(work["chwr_c"], errors="coerce")
    target_ts = int(current_ts) - 3600
    work = work.dropna(subset=["ts", "chwr_c"])
    work["_distance_s"] = (work["ts"] - target_ts).abs()
    work = work[work["_distance_s"] <= max(0, int(tolerance_s))]
    if work.empty:
        state.chiller_state.last_chwr_c = None
        state.chiller_state.last_ts = None
        return

    reference = work.sort_values(["_distance_s", "ts"]).iloc[0]
    state.chiller_state.last_chwr_c = float(reference["chwr_c"])
    state.chiller_state.last_ts = int(reference["ts"])


def resolve_hko_ocf_data_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    query_station = parse_qs(parsed.query).get("station", ["HKO"])[0] or "HKO"
    station = query_station.upper()

    if parsed.path.endswith("/index_uc.html"):
        return f"{parsed.scheme}://{parsed.netloc}/ocf/dat/{station}.xml", station

    if parsed.path.endswith(".xml"):
        path_name = os.path.basename(parsed.path)
        stem = os.path.splitext(path_name)[0]
        if stem:
            station = stem.upper()
        return url, station

    return f"{parsed.scheme}://{parsed.netloc}/ocf/dat/{station}.xml", station


def fetch_hko_ocf_weather(url: str, timeout_s: int = 20) -> tuple[pd.DataFrame, Dict[str, Any]]:
    data_url, station = resolve_hko_ocf_data_url(url)
    response = requests.get(
        data_url,
        headers={
            "Accept": "application/json,text/plain,*/*",
            "User-Agent": "hotel-icon-online-control/1.0",
        },
        timeout=timeout_s,
    )
    response.raise_for_status()
    payload = response.json()
    rows = payload.get("HourlyWeatherForecast", [])
    if not rows:
        raise RuntimeError("HKO OCF returned no HourlyWeatherForecast rows")

    records = []
    for row in rows:
        hour_text = str(row.get("ForecastHour", "")).strip()
        if not hour_text:
            continue
        try:
            local_ts = pd.to_datetime(hour_text, format="%Y%m%d%H").tz_localize(HONG_KONG_TZ)
        except Exception:
            continue

        temp = pd.to_numeric(row.get("ForecastTemperature"), errors="coerce")
        rhum = pd.to_numeric(row.get("ForecastRelativeHumidity"), errors="coerce")
        if pd.isna(temp) or pd.isna(rhum):
            continue

        records.append(
            {
                "datetime_utc": local_ts.tz_convert("UTC"),
                "temp": float(temp),
                "rhum": float(rhum),
            }
        )

    weather = (
        pd.DataFrame(records)
        .dropna(subset=["datetime_utc", "temp", "rhum"])
        .drop_duplicates(subset=["datetime_utc"])
        .sort_values("datetime_utc")
        .reset_index(drop=True)
    )
    if weather.empty:
        raise RuntimeError("HKO OCF rows have no usable temperature/RH values")

    meta = {
        "weather_source": "hko_ocf_forecast",
        "weather_hko_page_url": url,
        "weather_hko_data_url": data_url,
        "weather_hko_station": station,
        "weather_hko_last_modified": payload.get("LastModified"),
        "weather_hko_model_time": payload.get("ModelTime"),
        "weather_forecast_start_utc": weather["datetime_utc"].min().isoformat(),
        "weather_forecast_end_utc": weather["datetime_utc"].max().isoformat(),
    }
    return weather, meta


def save_weather_cache(weather: pd.DataFrame, meta: Dict[str, Any], path_text: str) -> None:
    path = Path(path_text)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for _, row in weather[["datetime_utc", "temp", "rhum"]].dropna().iterrows():
        records.append(
            {
                "datetime_utc": pd.Timestamp(row["datetime_utc"]).isoformat(),
                "temp": float(row["temp"]),
                "rhum": float(row["rhum"]),
            }
        )
    payload = {
        "saved_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "metadata": meta,
        "records": records,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def interpolate_weather_at_times(weather: pd.DataFrame, times: pd.Series | pd.DatetimeIndex) -> pd.DataFrame:
    lookup_index = pd.DatetimeIndex(pd.to_datetime(times, utc=True, format="ISO8601"))
    base = (
        weather[["datetime_utc", "temp", "rhum"]]
        .copy()
        .dropna(subset=["datetime_utc", "temp", "rhum"])
        .drop_duplicates(subset=["datetime_utc"])
        .sort_values("datetime_utc")
        .set_index("datetime_utc")
    )
    if base.empty:
        raise RuntimeError("weather interpolation received no weather rows")

    full_index = base.index.union(lookup_index).sort_values()
    aligned = base.reindex(full_index)
    aligned[["temp", "rhum"]] = aligned[["temp", "rhum"]].interpolate(method="time").ffill().bfill()
    values = aligned.reindex(lookup_index)[["temp", "rhum"]].reset_index(drop=True)
    if values[["temp", "rhum"]].isna().any().any():
        raise RuntimeError("weather interpolation did not fill temp/rhum")
    return values


def enrich_history_with_hko_forecast_weather(
    history_df: pd.DataFrame,
    url: str = DEFAULT_HKO_OCF_URL,
    horizon_steps: int = 4,
    step_minutes: int = 15,
    timeout_s: int = 20,
    last_success_weather_json: str = DEFAULT_LAST_SUCCESS_WEATHER_JSON,
) -> pd.DataFrame:
    if history_df.empty:
        return history_df

    weather, meta = fetch_hko_ocf_weather(url, timeout_s=timeout_s)
    if last_success_weather_json:
        save_weather_cache(weather, meta, last_success_weather_json)

    work = history_df.copy()
    work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, format="ISO8601")

    current_weather = interpolate_weather_at_times(weather, work["datetime_utc"])
    work["temp"] = pd.to_numeric(current_weather["temp"], errors="coerce")
    work["rhum"] = pd.to_numeric(current_weather["rhum"], errors="coerce")

    latest_requested_ts = work["datetime_utc"].max()
    future_columns: Dict[str, Any] = {}
    for step in range(1, horizon_steps + 1):
        minutes = step * step_minutes
        future_times = work["datetime_utc"] + pd.Timedelta(minutes=minutes)
        future_weather = interpolate_weather_at_times(weather, future_times)
        future_columns[f"temp_t+{minutes}"] = pd.to_numeric(future_weather["temp"], errors="coerce").to_numpy()
        future_columns[f"rhum_t+{minutes}"] = pd.to_numeric(future_weather["rhum"], errors="coerce").to_numpy()
    if future_columns:
        work = pd.concat([work, pd.DataFrame(future_columns, index=work.index)], axis=1)

    work = work.ffill().bfill()
    work["ts"] = pd.to_datetime(work["datetime_utc"], utc=True, format="ISO8601").dt.as_unit("s").astype("int64")
    work["weather_source"] = "hko_ocf_forecast"
    work["weather_error"] = None
    forecast_hours = horizon_steps * step_minutes / 60.0
    if abs(forecast_hours - round(forecast_hours)) < 1e-9:
        forecast_label = f"{int(round(forecast_hours))}h"
    else:
        forecast_label = f"{forecast_hours:.1f}h"
    work["weather_prediction_mode"] = f"hko_future_{forecast_label}"
    work["weather_latest_requested_utc"] = latest_requested_ts.isoformat()
    work["weather_prediction_lag_minutes"] = 0
    work["weather_prediction_lookup_utc"] = work["datetime_utc"].map(lambda ts: pd.Timestamp(ts).isoformat())
    work["weather_prediction_lookup_latest_utc"] = (
        work["datetime_utc"] + pd.Timedelta(minutes=horizon_steps * step_minutes)
    ).map(lambda ts: pd.Timestamp(ts).isoformat())
    for key, value in meta.items():
        work[key] = value
    return work


def enrich_history_with_meteostat_weather(
    history_df: pd.DataFrame,
    lat: float,
    lon: float,
    alt: float,
    horizon_steps: int = 4,
    step_minutes: int = 15,
    station_limit: int = DEFAULT_METEOSTAT_STATION_LIMIT,
    prediction_weather_lag_minutes: int = DEFAULT_WEATHER_PREDICTION_LAG_MINUTES,
    last_success_weather_json: str = DEFAULT_LAST_SUCCESS_WEATHER_JSON,
    default_temp_c: float = DEFAULT_WEATHER_FALLBACK_TEMP_C,
    default_rhum: float = DEFAULT_WEATHER_FALLBACK_RHUM,
) -> pd.DataFrame:
    if history_df.empty:
        return history_df

    work = history_df.copy()
    work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, format="ISO8601")

    weather_lag = pd.Timedelta(minutes=max(0, int(prediction_weather_lag_minutes)))
    requested_start = (work["datetime_utc"].min() - weather_lag).floor("h")
    requested_end = (work["datetime_utc"].max() - weather_lag).ceil("h")
    latest_requested_ts = work["datetime_utc"].max()
    errors: List[str] = []

    def target_index() -> pd.DatetimeIndex:
        start = (work["datetime_utc"].min() - weather_lag).floor(f"{step_minutes}min")
        end = (work["datetime_utc"].max() - weather_lag).ceil(f"{step_minutes}min")
        return pd.date_range(start=start, end=end, freq=f"{step_minutes}min", tz="UTC")

    def normalize_weather(raw_weather: pd.DataFrame) -> pd.DataFrame:
        if raw_weather is None or raw_weather.empty:
            raise RuntimeError("no hourly weather rows")

        weather = raw_weather.reset_index()
        time_col = "time" if "time" in weather.columns else weather.columns[0]
        weather["datetime_utc"] = pd.to_datetime(weather[time_col], utc=True, format="ISO8601")

        if "temp" not in weather.columns and "dwpt" in weather.columns:
            weather["temp"] = weather["dwpt"]
        if "temp" not in weather.columns or "rhum" not in weather.columns:
            raise RuntimeError("missing temp or rhum columns")

        weather = weather[["datetime_utc", "temp", "rhum"]].copy()
        weather["temp"] = pd.to_numeric(weather["temp"], errors="coerce")
        weather["rhum"] = pd.to_numeric(weather["rhum"], errors="coerce")
        weather = (
            weather
            .dropna(subset=["datetime_utc", "temp", "rhum"])
            .drop_duplicates(subset=["datetime_utc"])
            .sort_values("datetime_utc")
            .reset_index(drop=True)
        )
        if weather.empty:
            raise RuntimeError("weather rows have no usable temp/rhum values")
        return weather

    def resample_weather(weather: pd.DataFrame) -> pd.DataFrame:
        idx = target_index()
        base = (
            weather[["datetime_utc", "temp", "rhum"]]
            .drop_duplicates(subset=["datetime_utc"])
            .sort_values("datetime_utc")
            .set_index("datetime_utc")
        )
        full_index = base.index.union(idx)
        base = base.reindex(full_index).sort_index()
        base[["temp", "rhum"]] = base[["temp", "rhum"]].interpolate(method="time").ffill().bfill()
        aligned = base.reindex(idx)[["temp", "rhum"]].ffill().bfill().reset_index()
        aligned = aligned.rename(columns={"index": "datetime_utc"})
        if aligned[["temp", "rhum"]].isna().any().any():
            raise RuntimeError("weather interpolation did not fill temp/rhum")
        return aligned

    def merge_weather(
        weather: pd.DataFrame,
        source: str,
        meta: Dict[str, Any],
        error: Optional[str] = None,
    ) -> pd.DataFrame:
        weather = resample_weather(weather)
        merged = work.reset_index(drop=True).copy()

        lookup = pd.DataFrame(
            {
                "_row_order": range(len(merged)),
                "_weather_lookup_time": merged["datetime_utc"] - weather_lag,
            }
        )
        weather_lookup = weather.rename(columns={"datetime_utc": "_weather_lookup_time"}).sort_values(
            "_weather_lookup_time"
        )
        matched = pd.merge_asof(
            lookup.sort_values("_weather_lookup_time"),
            weather_lookup,
            on="_weather_lookup_time",
            direction="backward",
        )
        if matched[["temp", "rhum"]].isna().any().any():
            nearest = pd.merge_asof(
                lookup.sort_values("_weather_lookup_time"),
                weather_lookup,
                on="_weather_lookup_time",
                direction="nearest",
            )
            for col in ["temp", "rhum"]:
                matched[col] = matched[col].fillna(nearest[col])

        matched = matched.sort_values("_row_order").reset_index(drop=True)
        merged["weather_prediction_lookup_utc"] = matched["_weather_lookup_time"]
        merged["temp"] = pd.to_numeric(matched["temp"], errors="coerce").ffill().bfill()
        merged["rhum"] = pd.to_numeric(matched["rhum"], errors="coerce").ffill().bfill()

        future_columns: Dict[str, Any] = {}
        for step in range(1, horizon_steps + 1):
            minutes = step * step_minutes
            future_columns[f"temp_t+{minutes}"] = merged["temp"].to_numpy()
            future_columns[f"rhum_t+{minutes}"] = merged["rhum"].to_numpy()
        if future_columns:
            merged = pd.concat([merged, pd.DataFrame(future_columns, index=merged.index)], axis=1)

        merged = merged.ffill().bfill()
        merged["ts"] = pd.to_datetime(merged["datetime_utc"], utc=True, format="ISO8601").dt.as_unit("s").astype("int64")
        merged["weather_source"] = source
        merged["weather_error"] = error
        merged["weather_latest_requested_utc"] = latest_requested_ts.isoformat()
        merged["weather_prediction_lag_minutes"] = int(weather_lag.total_seconds() / 60)
        merged["weather_prediction_lookup_latest_utc"] = (
            latest_requested_ts - weather_lag
        ).isoformat()
        for key, value in meta.items():
            merged[key] = value
        return merged

    def save_last_success_weather(weather: pd.DataFrame, meta: Dict[str, Any]) -> None:
        path = Path(last_success_weather_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        aligned = resample_weather(weather)
        records = []
        for _, row in aligned.iterrows():
            records.append(
                {
                    "datetime_utc": pd.Timestamp(row["datetime_utc"]).isoformat(),
                    "temp": float(row["temp"]),
                    "rhum": float(row["rhum"]),
                }
            )
        payload = {
            "saved_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
            "metadata": meta,
            "records": records,
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str))

    def load_last_success_weather() -> tuple[Optional[pd.DataFrame], Dict[str, Any]]:
        path = Path(last_success_weather_json)
        if not path.exists():
            return None, {}
        payload = json.loads(path.read_text())
        records = payload.get("records", [])
        if not records:
            return None, {}
        weather = pd.DataFrame(records)
        weather["datetime_utc"] = pd.to_datetime(weather["datetime_utc"], utc=True, format="ISO8601")
        weather["temp"] = pd.to_numeric(weather["temp"], errors="coerce")
        weather["rhum"] = pd.to_numeric(weather["rhum"], errors="coerce")
        weather = weather.dropna(subset=["datetime_utc", "temp", "rhum"]).sort_values("datetime_utc")
        if weather.empty:
            return None, {}

        target_end = target_index().max()
        cache_end = weather["datetime_utc"].max()
        cache_shift = target_end - cache_end
        weather["datetime_utc"] = weather["datetime_utc"] + cache_shift

        saved_at = pd.to_datetime(payload.get("saved_at_utc"), utc=True, errors="coerce")
        cache_age_h = None
        if not pd.isna(saved_at):
            cache_age_h = float((pd.Timestamp.now(tz="UTC") - saved_at).total_seconds() / 3600.0)
        meta = {
            "weather_cache_shift_h": float(cache_shift.total_seconds() / 3600.0),
            "weather_cache_age_h": cache_age_h,
            "weather_cached_from_source": payload.get("metadata", {}).get("weather_source"),
        }
        return weather, meta

    def default_weather() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "datetime_utc": target_index(),
                "temp": float(default_temp_c),
                "rhum": float(default_rhum),
            }
        )

    def compact_error() -> str:
        if not errors:
            return "weather fetch failed"
        shown = errors[-8:]
        prefix = f"{len(errors)} Meteostat attempts failed"
        return prefix + ": " + " | ".join(shown)

    try:
        from meteostat import Point, config, hourly, stations

        cache_dir = Path(CURRENT_DIR) / "runtime" / "meteostat-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        config.cache_directory = str(cache_dir)
        config.cache_enable = True

        point = Point(lat, lon, alt)
        stations_df = stations.nearby(point)
        if stations_df is None or len(stations_df) == 0:
            raise RuntimeError("meteostat returned no nearby stations")
        if "distance" in stations_df.columns:
            stations_df = stations_df.sort_values("distance")

        nearest_available_end = min(requested_end, pd.Timestamp.now(tz="UTC").floor("h"))
        base_shift = max(requested_end - nearest_available_end, pd.Timedelta(0))
        extra_hours = [0, 1, 2, 3, 6, 12, 24, 48, 72, 120, 168, 336]
        shifts: List[pd.Timedelta] = []
        for hours in extra_hours:
            shift = base_shift + pd.Timedelta(hours=hours)
            if shift not in shifts:
                shifts.append(shift)

        for fallback_shift in shifts:
            start = requested_start - fallback_shift
            end = requested_end - fallback_shift
            for station_id, station_row in stations_df.head(max(1, int(station_limit))).iterrows():
                try:
                    raw_weather = hourly(
                        station_id,
                        start.to_pydatetime(),
                        end.to_pydatetime(),
                        timezone="UTC",
                    ).fetch()
                    weather = normalize_weather(raw_weather)
                    if fallback_shift > pd.Timedelta(0):
                        weather["datetime_utc"] = weather["datetime_utc"] + fallback_shift

                    meta = {
                        "weather_source": "meteostat_recent_history",
                        "weather_fallback_shift_h": float(fallback_shift.total_seconds() / 3600.0),
                        "weather_station_id": str(station_id),
                        "weather_station_name": station_row.get("name"),
                        "weather_station_distance_m": station_row.get("distance"),
                    }
                    save_last_success_weather(weather, meta)
                    return merge_weather(weather, "meteostat_recent_history", meta, error=None)
                except Exception as exc:
                    errors.append(
                        f"station={station_id},shift_h={fallback_shift.total_seconds() / 3600.0:.1f}: {exc}"
                    )
    except Exception as exc:
        errors.append(f"meteostat_setup: {exc}")

    cached_weather, cached_meta = load_last_success_weather()
    if cached_weather is not None:
        cached_error = compact_error()
        cached_meta.update(
            {
                "weather_source": "last_success_weather_cache",
                "weather_fallback_shift_h": cached_meta.get("weather_cache_shift_h"),
            }
        )
        return merge_weather(cached_weather, "last_success_weather_cache", cached_meta, error=cached_error)

    default_error = compact_error() + " | no last-success weather cache; using default weather"
    return merge_weather(
        default_weather(),
        "default_weather",
        {
            "weather_source": "default_weather",
            "weather_fallback_shift_h": None,
            "weather_station_id": None,
            "weather_station_name": None,
            "weather_station_distance_m": None,
            "weather_default_temp_c": float(default_temp_c),
            "weather_default_rhum": float(default_rhum),
        },
        error=default_error,
    )


def load_required_point_names(path: str) -> Optional[set[str]]:
    point_path = Path(path)
    if not point_path.exists():
        return None
    df = pd.read_excel(point_path)
    if "object_name" not in df.columns:
        return None
    return set(df["object_name"].dropna().astype(str).tolist())


def load_online_config(path: str | Path) -> Dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        return {}
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def parse_point_names(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        raw_items = value
    else:
        raw_items = str(value).split(",")
    return [
        str(item).strip()
        for item in raw_items
        if str(item).strip()
    ]


def parse_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_optional_bool(value: Any, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on", "enable", "enabled"}:
        return True
    if text in {"0", "false", "no", "n", "off", "disable", "disabled"}:
        return False
    return default


def file_mtime_s(path: str | Path) -> Optional[float]:
    try:
        return float(Path(path).stat().st_mtime)
    except OSError:
        return None


def parse_manual_field_chws_sp_reported_ts(value: Any) -> Optional[int]:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.tz_localize(HONG_KONG_TZ)
    else:
        parsed = parsed.tz_convert(HONG_KONG_TZ)
    return int(parsed.timestamp())


def select_previous_field_chws_sp(state: Any) -> Optional[float]:
    last_field_sp = getattr(state, "last_field_chws_sp_c", None)
    if last_field_sp is not None:
        return float(last_field_sp)

    # Backward-compatible migration for state files created before field and
    # recommendation state were separated. The saved chws_sp_c may contain an
    # AI recommendation, so prefer the operator's field baseline when present.
    manual_field_sp = getattr(state, "manual_field_chws_sp_value", None)
    if manual_field_sp is not None:
        return float(manual_field_sp)

    legacy_sp = getattr(state, "chws_sp_c", None)
    return float(legacy_sp) if legacy_sp is not None else None


def select_manual_field_chws_sp_override(
    state: Any,
    manual_sp_c: Optional[float],
    config_mtime_s: Optional[float],
) -> tuple[Optional[float], Dict[str, Any]]:
    previous_mtime = getattr(state, "manual_field_chws_sp_config_mtime", None)
    previous_value = getattr(state, "manual_field_chws_sp_value", None)
    state_has_sp = getattr(state, "chws_sp_c", None) is not None

    applied = False
    reason = "manual_config_missing"
    selected_sp = None

    if manual_sp_c is not None:
        if previous_mtime is None:
            last_state_ts = getattr(getattr(state, "chiller_state", None), "last_ts", None)
            config_is_newer_than_state = (
                config_mtime_s is not None
                and last_state_ts is not None
                and float(config_mtime_s) > float(last_state_ts) + 1e-6
            )
            if not state_has_sp:
                applied = True
                reason = "manual_initial_no_saved_sp"
            elif config_is_newer_than_state:
                applied = True
                reason = "manual_config_modified_since_last_run"
            else:
                # Existing systems may already have an old manual value in the
                # config. Treat it as a baseline until the file is saved again.
                reason = "manual_config_baselined"
        elif config_mtime_s is not None and config_mtime_s > float(previous_mtime) + 1e-6:
            applied = True
            reason = "manual_config_modified"
        else:
            reason = "manual_config_unchanged"

        if applied:
            selected_sp = float(manual_sp_c)

    setattr(state, "manual_field_chws_sp_config_mtime", config_mtime_s)
    setattr(state, "manual_field_chws_sp_value", manual_sp_c)

    return selected_sp, {
        "manual_field_chws_sp_c": manual_sp_c,
        "manual_field_chws_sp_effective_c": selected_sp,
        "manual_field_chws_sp_applied": int(applied),
        "manual_field_chws_sp_reason": reason,
        "manual_field_chws_sp_config_mtime": config_mtime_s,
        "manual_field_chws_sp_previous_config_mtime": previous_mtime,
        "manual_field_chws_sp_previous_value": previous_value,
    }


def build_parser() -> argparse.ArgumentParser:
    project_root = Path(CURRENT_DIR)
    runtime_dir = project_root / "runtime"
    parser = argparse.ArgumentParser(description="Run online chiller control from InfluxDB bacnet_points")
    parser.add_argument("--url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--org-id", default=os.getenv("HOTELICON_INFLUX_ORG_ID", os.getenv("INFLUX_ORG_ID")))
    parser.add_argument("--bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET))
    parser.add_argument("--token", default=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN))
    parser.add_argument("--measurement", default=os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_MEASUREMENT))
    parser.add_argument(
        "--publish-measurement",
        default=os.getenv("HOTELICON_INFLUX_PUBLISH_MEASUREMENT", DEFAULT_PUBLISH_MEASUREMENT),
    )
    parser.add_argument(
        "--prediction-measurement",
        default=os.getenv("HOTELICON_INFLUX_PREDICTION_MEASUREMENT", DEFAULT_PREDICTION_MEASUREMENT),
    )
    parser.add_argument(
        "--chws-sp-measurement",
        default=os.getenv("HOTELICON_INFLUX_CHWS_SP_MEASUREMENT", DEFAULT_CHWS_SP_MEASUREMENT),
        help="InfluxDB measurement for field/recommended chilled-water supply temperature setpoints.",
    )
    parser.add_argument(
        "--sequence-recommendation-measurement",
        default=os.getenv(
            "HOTELICON_INFLUX_SEQUENCE_RECOMMENDATION_MEASUREMENT",
            DEFAULT_SEQUENCE_RECOMMENDATION_MEASUREMENT,
        ),
        help="InfluxDB measurement for hourly chiller sequence recommendations.",
    )
    parser.add_argument(
        "--simulate-test-measurement",
        default=os.getenv("HOTELICON_INFLUX_SIMULATE_TEST_MEASUREMENT", DEFAULT_SIMULATE_TEST_MEASUREMENT),
        help="InfluxDB measurement for fake/manual-confirmation chiller sequence commands.",
    )
    parser.add_argument(
        "--simulate-test-current-sequence",
        default=os.getenv("HOTELICON_SIMULATE_TEST_CURRENT_SEQUENCE", DEFAULT_SIMULATE_TEST_CURRENT_SEQUENCE),
        help="Current WCC priority sequence used for fake publishes, e.g. 1243.",
    )
    parser.add_argument(
        "--simulate-test-sequence-demand-gap-s",
        type=int,
        default=int(os.getenv("HOTELICON_SIMULATE_TEST_SEQUENCE_DEMAND_GAP_S", str(DEFAULT_SEQUENCE_DEMAND_GAP_S))),
    )
    parser.add_argument(
        "--simulate-test-stop-start-gap-s",
        type=int,
        default=int(os.getenv("HOTELICON_SIMULATE_TEST_STOP_START_GAP_S", str(DEFAULT_STOP_START_GAP_S))),
    )
    parser.add_argument(
        "--point-source",
        default=os.getenv("HOTELICON_INFLUX_POINT_SOURCE", DEFAULT_POINT_SOURCE),
        choices=["field", "tag", "auto"],
    )
    parser.add_argument("--object-tag", default=os.getenv("HOTELICON_INFLUX_OBJECT_TAG", DEFAULT_OBJECT_TAG))
    parser.add_argument("--value-field", default=os.getenv("HOTELICON_INFLUX_VALUE_FIELD", DEFAULT_VALUE_FIELD))
    parser.add_argument("--required-points-xlsx", default=os.getenv("HOTELICON_REQUIRED_POINTS_XLSX", DEFAULT_REQUIRED_POINTS_XLSX))
    parser.add_argument(
        "--online-config-json",
        default=os.getenv("HOTELICON_ONLINE_CONFIG_JSON", DEFAULT_ONLINE_CONFIG_JSON),
        help=(
            "Runtime JSON config read on each run. Use this for point names "
            "that may change without restarting the hourly runner."
        ),
    )
    parser.add_argument(
        "--field-chws-sp-point-name",
        default=os.getenv("HOTELICON_FIELD_CHWS_SP_POINT_NAME", ""),
        help=(
            "Comma-separated bacnet object_name(s) for the field chilled-water "
            "supply temperature setpoint. The recommendation uses this value "
            "as the base before applying +/-0.5 C."
        ),
    )
    parser.add_argument(
        "--initial-field-chws-sp-c",
        type=float,
        default=parse_optional_float(os.getenv("HOTELICON_INITIAL_FIELD_CHWS_SP_C")),
        help=(
            "Manual initial field CHW supply temperature setpoint used only "
            "when no real field point and no saved state are available."
        ),
    )
    parser.add_argument(
        "--field-chws-sp-confirm-low-tolerance-c",
        type=float,
        default=float(os.getenv("HOTELICON_FIELD_CHWS_SP_CONFIRM_LOW_TOLERANCE_C", "0.25")),
        help="Lower tolerance used to confirm the previous CHWSSP recommendation from loop supply temperature.",
    )
    parser.add_argument(
        "--field-chws-sp-confirm-high-tolerance-c",
        type=float,
        default=float(os.getenv("HOTELICON_FIELD_CHWS_SP_CONFIRM_HIGH_TOLERANCE_C", "0.75")),
        help="Upper tolerance used to confirm the previous CHWSSP recommendation from loop supply temperature.",
    )
    parser.add_argument(
        "--field-chws-sp-loop-offset-c",
        type=float,
        default=float(os.getenv("HOTELICON_FIELD_CHWS_SP_LOOP_OFFSET_C", "0.5")),
        help=(
            "Expected offset between the field CHWSSP and the minimum loop "
            "supply temperature when confirming whether the site followed "
            "the previous recommendation."
        ),
    )
    parser.add_argument(
        "--field-chws-sp-confirm-block-after-stage-change-s",
        type=int,
        default=int(os.getenv("HOTELICON_FIELD_CHWS_SP_CONFIRM_BLOCK_AFTER_STAGE_CHANGE_S", str(2 * 3600))),
        help=(
            "Do not confirm a field CHWSSP change from loop supply temperature "
            "within this many seconds after a chiller stage/start/stop change, "
            "because the loop temperature may have changed due to machine operation."
        ),
    )
    parser.add_argument(
        "--enable-field-chws-sp-inference",
        action="store_true",
        default=parse_optional_bool(os.getenv("HOTELICON_ENABLE_FIELD_CHWS_SP_INFERENCE"), False),
        help=(
            "Enable automatic inference of field CHWSSP changes from loop/plant "
            "supply temperature. Disabled by default so the field setpoint can "
            "be supplied manually through online_config.json."
        ),
    )
    parser.add_argument("--history-hours", type=int, default=int(os.getenv("HOTELICON_HISTORY_HOURS", "12")))
    parser.add_argument("--window-minutes", type=int, default=int(os.getenv("HOTELICON_SAMPLE_MINUTES", "15")))
    parser.add_argument("--dt-s", type=int, default=int(os.getenv("HOTELICON_DT_S", "900")))
    parser.add_argument("--model-path", default=str(project_root / "models" / "XGB_1h_4pts_Load_Forecast_HK.pkl"))
    parser.add_argument(
        "--model-24h-path",
        default=os.getenv("HOTELICON_24H_MODEL_PATH", DEFAULT_24H_MODEL_PATH),
    )
    parser.add_argument("--disable-24h-prediction", action="store_true")
    parser.add_argument("--state-path", default=str(runtime_dir / "supervisor_state.json"))
    parser.add_argument(
        "--pump-rotation-state-path",
        default=str(runtime_dir / "pump_rotation_state.json"),
    )
    parser.add_argument(
        "--cwp-rotation-state-path",
        default=str(runtime_dir / "cwp_rotation_state.json"),
    )
    parser.add_argument("--output-json", default=str(runtime_dir / "last_command.json"))
    parser.add_argument(
        "--recommendation-history-path",
        default=os.getenv("HOTELICON_RECOMMENDATION_HISTORY_PATH", DEFAULT_RECOMMENDATION_HISTORY_PATH),
    )
    parser.add_argument("--disable-publish", action="store_true")
    parser.add_argument("--disable-prediction-publish", action="store_true")
    parser.add_argument("--disable-chws-sp-publish", action="store_true")
    parser.add_argument("--disable-sequence-recommendation-publish", action="store_true")
    parser.add_argument("--disable-simulate-test-publish", action="store_true")
    parser.add_argument("--disable-weather-fetch", action="store_true")
    parser.add_argument(
        "--disable-hko-weather-fetch",
        action="store_true",
        default=os.getenv("HOTELICON_DISABLE_HKO_WEATHER_FETCH", "").lower() in {"1", "true", "yes"},
    )
    parser.add_argument(
        "--hko-weather-url",
        default=os.getenv("HOTELICON_HKO_WEATHER_URL", DEFAULT_HKO_OCF_URL),
    )
    parser.add_argument(
        "--hko-weather-timeout-s",
        type=int,
        default=int(os.getenv("HOTELICON_HKO_WEATHER_TIMEOUT_S", "20")),
    )
    parser.add_argument("--weather-lat", type=float, default=float(os.getenv("HOTELICON_WEATHER_LAT", str(DEFAULT_METEOSTAT_LAT))))
    parser.add_argument("--weather-lon", type=float, default=float(os.getenv("HOTELICON_WEATHER_LON", str(DEFAULT_METEOSTAT_LON))))
    parser.add_argument("--weather-alt", type=float, default=float(os.getenv("HOTELICON_WEATHER_ALT", str(DEFAULT_METEOSTAT_ALT))))
    parser.add_argument(
        "--weather-station-limit",
        type=int,
        default=int(os.getenv("HOTELICON_WEATHER_STATION_LIMIT", str(DEFAULT_METEOSTAT_STATION_LIMIT))),
    )
    parser.add_argument(
        "--weather-prediction-lag-minutes",
        type=int,
        default=int(os.getenv("HOTELICON_WEATHER_PREDICTION_LAG_MINUTES", str(DEFAULT_WEATHER_PREDICTION_LAG_MINUTES))),
    )
    parser.add_argument(
        "--last-success-weather-json",
        default=os.getenv("HOTELICON_LAST_SUCCESS_WEATHER_JSON", DEFAULT_LAST_SUCCESS_WEATHER_JSON),
    )
    parser.add_argument(
        "--default-weather-temp-c",
        type=float,
        default=float(os.getenv("HOTELICON_DEFAULT_WEATHER_TEMP_C", str(DEFAULT_WEATHER_FALLBACK_TEMP_C))),
    )
    parser.add_argument(
        "--default-weather-rhum",
        type=float,
        default=float(os.getenv("HOTELICON_DEFAULT_WEATHER_RHUM", str(DEFAULT_WEATHER_FALLBACK_RHUM))),
    )
    parser.set_defaults(disable_publish=True, disable_prediction_publish=True, disable_chws_sp_publish=True,
                        disable_sequence_recommendation_publish=True, disable_simulate_test_publish=True)
    return parser


def _json_safe_value(value: Any) -> Any:
    try:
        if value is None or pd.isna(value):
            return None
    except Exception:
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _load_24h_feature_columns(forecaster: Any) -> List[str]:
    explicit = list(getattr(forecaster, "feature_columns", []) or [])
    if explicit:
        return [str(value) for value in explicit]

    history = int(getattr(forecaster, "history", 0) or 0)
    horizon = int(getattr(forecaster, "horizon", 0) or 0)
    target_minutes = list(getattr(forecaster, "target_minutes", []) or [])
    if len(target_minutes) < horizon:
        target_minutes = [15 * (idx + 1) for idx in range(horizon)]
    weather_cols = list(getattr(forecaster, "weather_cols", ["temp", "rhum"]) or ["temp", "rhum"])

    columns = [f"load_lag_{idx}" for idx in range(1, history + 1)]
    for minute in target_minutes[:horizon]:
        for weather_col in weather_cols:
            columns.append(f"{weather_col}_t+{minute}")
    return columns


def _snapshot_24h_input_row(latest_row: pd.Series, feature_columns: List[str]) -> Dict[str, Any]:
    snapshot_keys = {
        "datetime_utc",
        "ts",
        "load_kw",
        "load_source",
        "direct_cooling_load_kw",
        "meter_total_load_kw",
        "backup_meter_total_load_kw",
        "temp",
        "rhum",
        "weather_source",
        "weather_station_id",
        "weather_station_name",
        "weather_prediction_mode",
        "weather_prediction_lookup_utc",
        "weather_prediction_lookup_latest_utc",
        "weather_forecast_start_utc",
        "weather_forecast_end_utc",
    }
    snapshot_keys.update(feature_columns)
    return {
        key: _json_safe_value(latest_row.get(key))
        for key in sorted(snapshot_keys)
        if key in latest_row.index
    }


def select_load_display_snapshot(history_df: pd.DataFrame, window_minutes: int = 15) -> Dict[str, Any]:
    empty = {
        "load_display_kw": None,
        "load_display_time_utc": None,
        "load_display_source": "unavailable",
        "load_raw_kw": None,
        "load_raw_time_utc": None,
        "load_raw_source": None,
    }
    if history_df.empty or "datetime_utc" not in history_df.columns or "load_kw" not in history_df.columns:
        return empty

    work = history_df.copy()
    work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, errors="coerce", format="mixed")
    work["load_kw"] = pd.to_numeric(work["load_kw"], errors="coerce")
    work = work.dropna(subset=["datetime_utc", "load_kw"]).reset_index(drop=True)
    if work.empty:
        return empty

    raw_row = work.iloc[-1]
    raw_time = raw_row["datetime_utc"]
    window = max(1, int(window_minutes or 15))
    aligned = work[
        (work["datetime_utc"].dt.second == 0)
        & (work["datetime_utc"].dt.microsecond == 0)
        & (work["datetime_utc"].dt.minute % window == 0)
    ]
    if aligned.empty:
        display_row = raw_row
        display_source = "latest_available"
    else:
        display_row = aligned.iloc[-1]
        display_source = f"last_complete_{window}min_window"

    return {
        "load_display_kw": _json_safe_value(display_row.get("load_kw")),
        "load_display_time_utc": _json_safe_value(display_row.get("datetime_utc")),
        "load_display_source": display_source,
        "load_raw_kw": _json_safe_value(raw_row.get("load_kw")),
        "load_raw_time_utc": _json_safe_value(raw_time),
        "load_raw_source": _json_safe_value(raw_row.get("load_source")),
    }


def _snapshot_24h_weather_context(latest_row: pd.Series) -> Dict[str, Any]:
    keys = [
        "weather_source",
        "weather_station_id",
        "weather_station_name",
        "weather_station_distance_m",
        "weather_fallback_shift_h",
        "weather_cache_age_h",
        "weather_prediction_mode",
        "weather_prediction_lag_minutes",
        "weather_prediction_lookup_utc",
        "weather_prediction_lookup_latest_utc",
        "weather_hko_page_url",
        "weather_hko_data_url",
        "weather_hko_station",
        "weather_hko_last_modified",
        "weather_hko_model_time",
        "weather_forecast_start_utc",
        "weather_forecast_end_utc",
        "temp",
        "rhum",
    ]
    return {
        key: _json_safe_value(latest_row.get(key))
        for key in keys
        if key in latest_row.index
    }


def build_24h_load_prediction(
    latest_row: pd.Series,
    model_path: str,
    disabled: bool = False,
) -> Dict[str, Any]:
    if disabled:
        return {
            "prediction_24h_source": "disabled",
            "model_24h_error": "24h_prediction_disabled",
        }

    forecaster, model_error = load_forecaster_safe(model_path)
    if forecaster is None:
        return {
            "prediction_24h_source": None,
            "model_24h_error": model_error,
        }

    try:
        row_dict = latest_row.to_dict()
        feature_matrix = forecaster.build_features_from_row(row_dict)
        feature_values = [float(value) for value in feature_matrix.reshape(-1)]
        feature_columns = _load_24h_feature_columns(forecaster)
        prediction = forecaster.predict_from_row(row_dict)
        seq = [float(value) for value in prediction.get("load_pred_seq_kw", [])]
        dt_s = int(prediction.get("load_pred_dt_s", 15 * 60))
        if not seq:
            raise RuntimeError("24h model returned empty prediction sequence")

        data_time = pd.to_datetime(latest_row.get("datetime_utc"), utc=True, errors="coerce")
        if pd.isna(data_time):
            data_time = pd.to_datetime(float(latest_row.get("ts")), unit="s", utc=True)

        times_utc = [
            (data_time + pd.Timedelta(seconds=dt_s * (idx + 1))).isoformat()
            for idx in range(len(seq))
        ]
        peak_idx = max(range(len(seq)), key=lambda idx: seq[idx])
        peak_time_hkt = pd.to_datetime(times_utc[peak_idx], utc=True).tz_convert(HONG_KONG_TZ).isoformat()
        return {
            "prediction_24h_source": "xgboost_24h_model",
            "model_24h_error": None,
            "load_pred_24h_seq_kw": seq,
            "load_pred_24h_dt_s": dt_s,
            "load_pred_24h_times_utc": times_utc,
            "load_pred_24h_peak_kw": float(seq[peak_idx]),
            "load_pred_24h_peak_time_hkt": peak_time_hkt,
            "load_pred_24h_input": {
                "model_path": model_path,
                "issue_time_utc": data_time.isoformat(),
                "feature_columns": feature_columns,
                "feature_values": feature_values,
                "row_snapshot": _snapshot_24h_input_row(latest_row, feature_columns),
                "weather_context": _snapshot_24h_weather_context(latest_row),
            },
        }
    except Exception as exc:
        return {
            "prediction_24h_source": None,
            "model_24h_error": str(exc),
        }


def build_chwst_window_strategy_output(
    state: Any,
    *,
    now_ts: int | None = None,
) -> Dict[str, Any]:
    transition_ts = int(getattr(state, "chwst_transition_ts", -1) or -1)
    hold_s = 4 * 3600
    hold_remaining = 0
    if now_ts is not None and transition_ts >= 0:
        hold_remaining = max(0, hold_s - max(0, int(now_ts) - transition_ts))
    return {
        "window_id": getattr(state, "chwst_window_id", ""),
        "window_start_ts": getattr(state, "chwst_window_start_ts", -1),
        "window_end_ts": getattr(state, "chwst_window_end_ts", -1),
        "locked_target_c": getattr(state, "chwst_window_target_c", None),
        "forecast_sample_count": getattr(state, "chwst_window_forecast_sample_count", 0),
        "forecast_p90_kw": getattr(state, "chwst_window_forecast_p90_kw", None),
        "actual_units": list(getattr(state, "chwst_window_units", []) or []),
        "effective_capacity_kw": getattr(state, "chwst_window_effective_capacity_kw", None),
        "capacity_utilization": getattr(state, "chwst_window_capacity_utilization", None),
        "current_chws_c": getattr(state, "chwst_window_current_chws_c", None),
        "current_chwr_c": getattr(state, "chwst_window_current_chwr_c", None),
        "current_delta_t_c": getattr(state, "chwst_window_delta_t_c", None),
        "current_load_kw": getattr(state, "chwst_window_current_load_kw", None),
        "estimated_chwr_c": getattr(state, "chwst_window_estimated_chwr_c", None),
        "reason": getattr(state, "chwst_window_reason", ""),
        "safety_ts": getattr(state, "chwst_window_safety_ts", -1),
        "safety_reason": getattr(state, "chwst_window_safety_reason", ""),
        "transition_ts": transition_ts,
        "transition_from_c": getattr(state, "chwst_transition_from_c", None),
        "transition_to_c": getattr(state, "chwst_transition_to_c", None),
        "hold_remaining_s": hold_remaining,
        "lock_anchor_ts": int(getattr(state, "chwst_lock_anchor_ts", -1) or -1),
        "lock_source": str(getattr(state, "chwst_lock_source", "") or ""),
        "lock_remaining_s": int(
            getattr(state, "chwst_lock_remaining_s", 0) or 0
        ),
        "lock_safety_override": bool(
            getattr(state, "chwst_lock_safety_override", False)
        ),
        "raise_votes": int(getattr(state, "chwst_raise_votes", 0) or 0),
        "lower_votes": int(getattr(state, "chwst_lower_votes", 0) or 0),
        "pressure_threshold_c": getattr(state, "chwst_pressure_threshold_c", None),
        "pressure_reasons": list(getattr(state, "chwst_pressure_reasons", []) or []),
        "daily_cycle_id": getattr(state, "chwst_daily_cycle_id", ""),
        "daily_lower_done": bool(
            getattr(state, "chwst_daily_lower_done", False)
        ),
        "daily_raise_done": bool(
            getattr(state, "chwst_daily_raise_done", False)
        ),
        "daily_safety_lock_7": bool(
            getattr(state, "chwst_daily_safety_lock_7", False)
        ),
    }


def build_staging_policy_output(state: Any) -> Dict[str, Any]:
    return {
        "period_name": getattr(state, "staging_period_name", ""),
        "confirmed_capacity_tier": getattr(state, "confirmed_capacity_tier", ""),
        "risk_load_kw": getattr(state, "staging_risk_load_kw", None),
        "forecast_2h_peak_kw": getattr(state, "staging_forecast_2h_peak_kw", None),
        "reason": getattr(state, "staging_reason", ""),
        "mild_weather_mode_active": bool(
            getattr(state, "mild_weather_mode_active", False)
        ),
        "downshift_votes": int(getattr(state, "capacity_tier_downshift_votes", 0) or 0),
        "tier_change_ts": int(getattr(state, "capacity_tier_change_ts", -1) or -1),
        "confirmed_target_units": list(getattr(state, "confirmed_target_units", []) or []),
        "pending_start_units": list(getattr(state, "pending_chiller_start", []) or []),
        "pending_stop_units": list(getattr(state, "pending_chiller_stop", []) or []),
    }


def _optional_binary_value(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    try:
        numeric = int(float(value))
    except (TypeError, ValueError):
        return None
    return numeric if numeric in (0, 1) else None


def _ce_fault(row: pd.Series, point: str) -> int:
    """Normalize CE: 1=fault, 0=normal; missing/invalid fails safe as fault."""
    value = _optional_binary_value(row.get(point))
    return 1 if value is None else int(value)


def build_pump_rotation_advice(
    *,
    latest_row: pd.Series,
    sensors: Any,
    supervisor_state: Any,
    command: Any,
    protection_log: Dict[str, Any],
    state_path: str | Path,
    initial_history: Optional[pd.DataFrame] = None,
) -> tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    pump_state = load_pump_rotation_state(state_path)
    if not pump_state.initialized:
        if initial_history is None:
            return None, {
                "status": "disabled",
                "reason": "history_initialization_required",
            }
        pump_state = initialize_from_history(initial_history)
        if not pump_state.initialized:
            return None, {
                "status": "disabled",
                "reason": "history_initialization_empty",
            }

    pump_on = {
        idx: _optional_binary_value(latest_row.get(f"SCHWP{idx}_on"))
        for idx in range(1, 7)
    }
    pump_available = {
        idx: int(_optional_binary_value(latest_row.get(f"SCHWP{idx}_fault")) == 0)
        for idx in range(1, 7)
    }
    now_utc = pd.to_datetime(getattr(sensors, "ts", None), unit="s", utc=True, errors="coerce")
    if pd.isna(now_utc):
        return None, {"status": "disabled", "reason": "invalid_sensor_timestamp"}

    pump_state = reconcile_outstanding_rotation(
        pump_state,
        now_utc,
        pump_on,
        pump_available,
    )
    pump_state = accumulate_runtime(pump_state, now_utc, pump_on)
    transition_active = bool(
        list(getattr(command, "chiller_start", []) or [])
        or list(getattr(command, "chiller_stop", []) or [])
        or list(getattr(supervisor_state, "pending_chiller_start", []) or [])
        or list(getattr(supervisor_state, "pending_chiller_stop", []) or [])
    )
    advice, pump_state = evaluate_rotation(
        now_utc=now_utc,
        pump_on=pump_on,
        pump_available=pump_available,
        current_load_kw=getattr(sensors, "load_kw", None),
        forecast_2h_peak_kw=getattr(
            supervisor_state,
            "staging_forecast_2h_peak_kw",
            None,
        ),
        chwr_change_1h_c=protection_log.get("chwr_slope_c_per_h"),
        chiller_transition_active=transition_active,
        state=pump_state,
    )
    outstanding_display = None
    if pump_state.outstanding:
        outstanding_display = dict(pump_state.outstanding)
        if advice:
            outstanding_display.update(advice)
        else:
            try:
                from_idx = int(
                    str(outstanding_display["from_pump"]).replace("SCHWP", "")
                )
                to_idx = int(
                    str(outstanding_display["to_pump"]).replace("SCHWP", "")
                )
                outstanding_display.update(
                    {
                        "from_runtime_h": round(pump_state.runtime_hours[from_idx], 3),
                        "to_runtime_h": round(pump_state.runtime_hours[to_idx], 3),
                        "runtime_difference_h": round(
                            pump_state.runtime_hours[from_idx]
                            - pump_state.runtime_hours[to_idx],
                            3,
                        ),
                        "manual_only": True,
                        "command_published": False,
                    }
                )
            except (KeyError, ValueError):
                outstanding_display = None
    save_pump_rotation_state(state_path, pump_state)
    return advice, {
        "status": "ready",
        "initialized": True,
        "runtime_hours": dict(pump_state.runtime_hours),
        "pump_available": pump_available,
        "outstanding": pump_state.outstanding,
        "outstanding_display": outstanding_display,
    }


def effective_cwp_required_counts(sensors: Any) -> Dict[str, int]:
    """Return CWP counts required by effectively running large/small chillers."""
    chiller_on = getattr(sensors, "chiller_on", {}) or {}
    chiller_available = getattr(sensors, "chiller_available", {}) or {}
    chiller_fault = getattr(sensors, "chiller_fault", {}) or {}

    def effective_on(chiller: str) -> int:
        if int(chiller_on.get(chiller, 0)) != 1:
            return 0
        if chiller_available and int(chiller_available.get(chiller, 0)) != 1:
            return 0
        if int(chiller_fault.get(chiller, 0)) == 1:
            return 0
        return 1

    return {
        "A": sum(effective_on(chiller) for chiller in ("WCC1", "WCC2", "WCC3")),
        "B": effective_on("WCC4"),
    }


def build_cwp_rotation_advice(
    *,
    latest_row: pd.Series,
    sensors: Any,
    supervisor_state: Any,
    command: Any,
    protection_log: Dict[str, Any],
    state_path: str | Path,
    initial_history: Optional[pd.DataFrame] = None,
) -> tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    cwp_state = load_cwp_rotation_state(state_path)
    if not cwp_state.initialized:
        if initial_history is None:
            return None, {"status": "disabled", "reason": "history_initialization_required"}
        cwp_state = initialize_cwp_from_history(initial_history)
        if not cwp_state.initialized:
            return None, {"status": "disabled", "reason": "history_initialization_empty"}

    pump_on = {
        idx: _optional_binary_value(latest_row.get(f"CWP{idx}_on"))
        for idx in range(1, 7)
    }
    pump_available = {
        idx: int(_optional_binary_value(latest_row.get(f"CWP{idx}_fault")) == 0)
        for idx in range(1, 7)
    }
    required_counts = effective_cwp_required_counts(sensors)
    now_utc = pd.to_datetime(getattr(sensors, "ts", None), unit="s", utc=True, errors="coerce")
    if pd.isna(now_utc):
        return None, {"status": "disabled", "reason": "invalid_sensor_timestamp"}

    cwp_state = reconcile_cwp_outstanding_rotation(
        cwp_state, now_utc, pump_on, pump_available, required_counts
    )
    cwp_state = accumulate_cwp_runtime(cwp_state, now_utc, pump_on)
    transition_active = bool(
        list(getattr(command, "chiller_start", []) or [])
        or list(getattr(command, "chiller_stop", []) or [])
        or list(getattr(supervisor_state, "pending_chiller_start", []) or [])
        or list(getattr(supervisor_state, "pending_chiller_stop", []) or [])
    )
    advice, cwp_state = evaluate_cwp_rotation(
        now_utc=now_utc,
        pump_on=pump_on,
        pump_available=pump_available,
        required_counts=required_counts,
        current_load_kw=getattr(sensors, "load_kw", None),
        forecast_2h_peak_kw=getattr(supervisor_state, "staging_forecast_2h_peak_kw", None),
        chwr_change_1h_c=protection_log.get("chwr_slope_c_per_h"),
        chiller_transition_active=transition_active,
        state=cwp_state,
    )
    outstanding_display = None
    if cwp_state.outstanding:
        outstanding_display = dict(cwp_state.outstanding)
        if advice:
            outstanding_display.update(advice)
        else:
            try:
                from_idx = int(str(outstanding_display["from_pump"]).replace("CWP", ""))
                to_idx = int(str(outstanding_display["to_pump"]).replace("CWP", ""))
                outstanding_display.update({
                    "from_runtime_h": round(cwp_state.runtime_hours[from_idx], 3),
                    "to_runtime_h": round(cwp_state.runtime_hours[to_idx], 3),
                    "runtime_difference_h": round(
                        cwp_state.runtime_hours[from_idx] - cwp_state.runtime_hours[to_idx], 3
                    ),
                    "manual_only": True,
                    "command_published": False,
                })
            except (KeyError, ValueError):
                outstanding_display = None
    save_cwp_rotation_state(state_path, cwp_state)
    return advice, {
        "status": "ready",
        "initialized": True,
        "runtime_hours": dict(cwp_state.runtime_hours),
        "pump_available": pump_available,
        "required_counts": required_counts,
        "outstanding": cwp_state.outstanding,
        "outstanding_display": outstanding_display,
    }


def main() -> None:
    args = build_parser().parse_args()

    online_config_mtime_s = file_mtime_s(args.online_config_json)
    online_config = load_online_config(args.online_config_json)
    field_chws_sp_source = (
        online_config.get("field_chws_sp_point_names")
        or online_config.get("field_chws_sp_point_name")
        or args.field_chws_sp_point_name
    )
    field_chws_sp_points = parse_point_names(field_chws_sp_source)
    initial_field_chws_sp_c = parse_optional_float(
        online_config.get("initial_field_chws_sp_c", args.initial_field_chws_sp_c)
    )
    manual_field_chws_sp_c = parse_optional_float(
        online_config.get("manual_field_chws_sp_c")
    )
    manual_field_chws_sp_reported_ts = parse_manual_field_chws_sp_reported_ts(
        online_config.get("manual_field_chws_sp_last_reported_hkt")
    )
    field_chws_sp_confirm_low_tolerance_c = float(
        online_config.get(
            "field_chws_sp_confirm_low_tolerance_c",
            args.field_chws_sp_confirm_low_tolerance_c,
        )
    )
    field_chws_sp_confirm_high_tolerance_c = float(
        online_config.get(
            "field_chws_sp_confirm_high_tolerance_c",
            args.field_chws_sp_confirm_high_tolerance_c,
        )
    )
    field_chws_sp_loop_offset_c = float(
        online_config.get(
            "field_chws_sp_loop_offset_c",
            args.field_chws_sp_loop_offset_c,
        )
    )
    field_chws_sp_confirm_block_after_stage_change_s = int(
        online_config.get(
            "field_chws_sp_confirm_block_after_stage_change_s",
            args.field_chws_sp_confirm_block_after_stage_change_s,
        )
    )
    enable_field_chws_sp_inference = parse_optional_bool(
        online_config.get(
            "enable_field_chws_sp_inference",
            args.enable_field_chws_sp_inference,
        ),
        default=False,
    )
    required_names = load_required_point_names(args.required_points_xlsx)
    object_names = list(DEFAULT_BACNET_OBJECTS)
    if required_names is not None:
        object_names = [name for name in object_names if name in required_names]
    for point_name in SCHWP_RUN_STATUS_POINTS.values():
        if point_name not in object_names:
            object_names.append(point_name)
    for point_name in CWP_RUN_STATUS_POINTS.values():
        if point_name not in object_names:
            object_names.append(point_name)
    for point_name in (
        list(WCC_FAULT_POINTS.values())
        + list(TOWER_FAULT_POINTS.values())
        + list(SCHWP_FAULT_POINTS.values())
        + list(CWP_FAULT_POINTS.values())
    ):
        if point_name not in object_names:
            object_names.append(point_name)
    for point_name in field_chws_sp_points:
        if point_name not in object_names:
            object_names.append(point_name)

    fetcher = InfluxFetcher(
        base_url=args.url,
        token=args.token,
        bucket=args.bucket,
        org=args.org,
        org_id=args.org_id,
    )

    if args.point_source == "auto":
        try:
            raw_history_df = fetcher.read_bacnet_points(
                history_hours=args.history_hours,
                window_minutes=max(1, args.window_minutes),
                measurement=args.measurement,
                object_names=object_names,
                point_source="field",
                object_tag=args.object_tag,
                value_field=args.value_field,
            )
            resolved_point_source = "field"
        except Exception:
            raw_history_df = fetcher.read_bacnet_points(
                history_hours=args.history_hours,
                window_minutes=max(1, args.window_minutes),
                measurement=args.measurement,
                object_names=object_names,
                point_source="tag",
                object_tag=args.object_tag,
                value_field=args.value_field,
            )
            resolved_point_source = "tag"
    else:
        raw_history_df = fetcher.read_bacnet_points(
            history_hours=args.history_hours,
            window_minutes=max(1, args.window_minutes),
            measurement=args.measurement,
            object_names=object_names,
            point_source=args.point_source,
            object_tag=args.object_tag,
            value_field=args.value_field,
        )
        resolved_point_source = args.point_source

    raw_history_df = normalize_history(raw_history_df)
    history_df = bacnet_history_to_controller_df_with_config(
        raw_history_df,
        field_chws_sp_points=field_chws_sp_points,
    )

    weather_error = None
    weather_horizon_steps = 4 if args.disable_24h_prediction else 96
    if not args.disable_weather_fetch:
        hko_error = None
        hko_weather_used = False
        if not args.disable_hko_weather_fetch:
            try:
                history_df = enrich_history_with_hko_forecast_weather(
                    history_df=history_df,
                    url=args.hko_weather_url,
                    horizon_steps=weather_horizon_steps,
                    step_minutes=15,
                    timeout_s=args.hko_weather_timeout_s,
                    last_success_weather_json=args.last_success_weather_json,
                )
                hko_weather_used = True
            except Exception as exc:
                hko_error = f"hko_weather_failed: {exc}"

        if not hko_weather_used:
            try:
                history_df = enrich_history_with_meteostat_weather(
                    history_df=history_df,
                    lat=args.weather_lat,
                    lon=args.weather_lon,
                    alt=args.weather_alt,
                    horizon_steps=weather_horizon_steps,
                    step_minutes=15,
                    station_limit=args.weather_station_limit,
                    prediction_weather_lag_minutes=args.weather_prediction_lag_minutes,
                    last_success_weather_json=args.last_success_weather_json,
                    default_temp_c=args.default_weather_temp_c,
                    default_rhum=args.default_weather_rhum,
                )
                if "weather_error" in history_df.columns:
                    weather_errors = history_df["weather_error"].dropna().astype(str)
                    weather_errors = weather_errors[weather_errors.str.len() > 0]
                    if not weather_errors.empty:
                        weather_error = weather_errors.iloc[-1]
                if hko_error:
                    weather_error = f"{hko_error} | {weather_error}" if weather_error else hko_error
            except Exception as exc:
                weather_error = f"{hko_error} | meteostat_weather_failed: {exc}" if hko_error else str(exc)
        elif "weather_error" in history_df.columns:
            weather_errors = history_df["weather_error"].dropna().astype(str)
            weather_errors = weather_errors[weather_errors.str.len() > 0]
            if not weather_errors.empty:
                weather_error = weather_errors.iloc[-1]
    else:
        weather_error = "weather_fetch_disabled"

    history_df = add_load_lags(history_df, history=LAG_HISTORY)
    if history_df.empty:
        raise RuntimeError("No usable rows after bacnet point mapping.")

    forecaster, model_error = load_forecaster_safe(args.model_path)
    sup, state, _ = build_controller(dt_s=args.dt_s)

    persisted_state = load_supervisor_state(args.state_path)
    if persisted_state is not None:
        state = persisted_state
        if not state.prev_chiller_on or state.chiller_state.last_ts is None:
            state = hydrate_state_from_history(state, history_df)
    else:
        state = hydrate_state_from_history(state, history_df)

    effective_manual_field_chws_sp_c, manual_field_chws_sp_info = select_manual_field_chws_sp_override(
        state=state,
        manual_sp_c=manual_field_chws_sp_c,
        config_mtime_s=online_config_mtime_s,
    )

    latest_row = history_df.iloc[-1].copy()
    field_sp_info = resolve_field_chws_sp(
        row=latest_row,
        cfg=sup.cfg,
        previous_sp_c=select_previous_field_chws_sp(state),
        manual_sp_c=effective_manual_field_chws_sp_c,
        initial_sp_c=initial_field_chws_sp_c,
        last_recommended_sp_c=getattr(state, "last_recommended_chws_sp_c", None),
        loop_offset_c=field_chws_sp_loop_offset_c,
        confirm_low_tolerance_c=field_chws_sp_confirm_low_tolerance_c,
        confirm_high_tolerance_c=field_chws_sp_confirm_high_tolerance_c,
        last_stage_change_ts=getattr(state, "last_stage_change_ts", None),
        confirm_block_after_stage_change_s=field_chws_sp_confirm_block_after_stage_change_s,
        enable_temperature_inference=enable_field_chws_sp_inference,
    )
    field_sp_info.update(manual_field_chws_sp_info)
    if field_sp_info.get("field_chws_sp_c") is not None:
        latest_row["field_chws_sp_c"] = field_sp_info["field_chws_sp_c"]
        latest_row["field_chws_sp_source"] = field_sp_info.get("field_chws_sp_source")

    prediction_24h = build_24h_load_prediction(
        latest_row=latest_row,
        model_path=args.model_24h_path,
        disabled=args.disable_24h_prediction,
    )
    sensors, prediction_source = row_to_sensors(latest_row, forecaster)
    try:
        terminal_comfort = fetch_terminal_comfort(fetcher, sensors.ts)
        terminal_comfort["source"] = "hotelicon_TEST/hotelicon_points"
    except Exception as exc:
        terminal_comfort = assess_terminal_comfort({}, sensors.ts)
        terminal_comfort["source"] = "unavailable"
        terminal_comfort["error"] = str(exc)
    apply_comfort_to_sensors(sensors, terminal_comfort)
    manual_small_mode = assess_confirmed_small_only_mode(
        online_config.get("manual_small_only_mode"), latest_row
    )
    terminal_comfort["manual_small_mode"] = manual_small_mode
    if manual_small_mode["manual_review_required"]:
        # An explicitly registered bypass needs operator review every hour.
        # Never publish staging or CHWST commands while this mode is registered.
        args.disable_publish = True
        args.disable_chws_sp_publish = True
        args.disable_sequence_recommendation_publish = True
        args.disable_simulate_test_publish = True
    if manual_small_mode["status"] == "confirmed_small_only":
        sensors.chiller_on[str(manual_small_mode["large_unit"])] = 0
        sensors.chiller_on["WCC4"] = 1
    sensors.manual_field_chws_sp_reported_ts = manual_field_chws_sp_reported_ts
    if prediction_24h.get("load_pred_24h_seq_kw") is not None:
        sensors.load_pred_24h_seq_kw = prediction_24h.get("load_pred_24h_seq_kw")
        sensors.load_pred_24h_dt_s = prediction_24h.get("load_pred_24h_dt_s")
        sensors.load_pred_24h_times_utc = prediction_24h.get("load_pred_24h_times_utc")
    set_one_hour_mrt_chwr_reference(state, history_df, sensors.ts)
    shadow_pre_step_state = capture_shadow_pre_step_state_nonfatal(state)
    pre_step_state = SimpleNamespace(
        chiller_state=SimpleNamespace(
            last_chwr_c=state.chiller_state.last_chwr_c,
            last_ts=state.chiller_state.last_ts,
        )
    )
    cmd = sup.step(sensors, state, dt_s=args.dt_s)
    if manual_small_mode["manual_review_required"]:
        cmd.chiller_start.clear()
        cmd.chiller_stop.clear()
        cmd.chws_sp_c = (
            sensors.field_chws_sp_c
            if sensors.field_chws_sp_c is not None
            else (state.chws_sp_c if state.chws_sp_c is not None else sup.cfg.chws_sp_min_c)
        )
        cmd.notes.append("ManualSmallOnly: operator_review_required; publish_disabled")
    field_sp_info["chws_sp_action"] = getattr(state, "last_chws_sp_action", None)
    field_sp_info["recommended_chws_sp_c"] = cmd.chws_sp_c
    protection_log = build_protection_log(
        sensors=sensors,
        state=pre_step_state,
        cfg=sup.chiller_seq.cfg,
        cmd=cmd,
        notes=cmd.notes,
    )

    pump_rotation_initial_history = None
    cwp_rotation_initial_history = None
    pump_rotation_initialization_error = None
    cwp_rotation_initialization_error = None
    needs_schwp_history = not load_pump_rotation_state(args.pump_rotation_state_path).initialized
    needs_cwp_history = not load_cwp_rotation_state(args.cwp_rotation_state_path).initialized
    if needs_schwp_history or needs_cwp_history:
        try:
            rotation_initial_history = fetcher.read_bacnet_points(
                history_hours=90 * 24,
                window_minutes=max(1, args.window_minutes),
                measurement=args.measurement,
                object_names=(
                    (list(SCHWP_RUN_STATUS_POINTS.values()) if needs_schwp_history else [])
                    + (list(CWP_RUN_STATUS_POINTS.values()) if needs_cwp_history else [])
                ),
                point_source=resolved_point_source,
                object_tag=args.object_tag,
                value_field=args.value_field,
            )
            rotation_initial_history = normalize_history(rotation_initial_history)
            if needs_schwp_history:
                pump_rotation_initial_history = rotation_initial_history
            if needs_cwp_history:
                cwp_rotation_initial_history = rotation_initial_history
        except Exception as exc:
            if needs_schwp_history:
                pump_rotation_initialization_error = str(exc)
            if needs_cwp_history:
                cwp_rotation_initialization_error = str(exc)

    if pump_rotation_initialization_error is None:
        pump_rotation_advice, pump_rotation_status = build_pump_rotation_advice(
            latest_row=latest_row,
            sensors=sensors,
            supervisor_state=state,
            command=cmd,
            protection_log=protection_log,
            state_path=args.pump_rotation_state_path,
            initial_history=pump_rotation_initial_history,
        )
    else:
        pump_rotation_advice = None
        pump_rotation_status = {
            "status": "disabled",
            "reason": "history_initialization_failed",
            "error": pump_rotation_initialization_error,
        }

    if cwp_rotation_initialization_error is None:
        try:
            cwp_rotation_advice, cwp_rotation_status = build_cwp_rotation_advice(
                latest_row=latest_row,
                sensors=sensors,
                supervisor_state=state,
                command=cmd,
                protection_log=protection_log,
                state_path=args.cwp_rotation_state_path,
                initial_history=cwp_rotation_initial_history,
            )
        except Exception as exc:
            cwp_rotation_advice = None
            cwp_rotation_status = {
                "status": "disabled",
                "reason": "cwp_rotation_advisor_failed",
                "error": str(exc),
            }
    else:
        cwp_rotation_advice = None
        cwp_rotation_status = {
            "status": "disabled",
            "reason": "history_initialization_failed",
            "error": cwp_rotation_initialization_error,
        }

    publish_error = None
    publish_needed = command_requires_publish(sensors, cmd)
    publish_skipped_reason = None
    publish_line = None
    control_chiller_on = display_actual_on_map(sensors.chiller_on)
    target_on = {
        chiller: int(
            control_chiller_on.get(chiller, 0)
            - int(chiller in cmd.chiller_stop)
            + int(chiller in cmd.chiller_start)
        )
        for chiller in CHILLERS
    }
    recommended_on_map = build_effective_recommended_on_map(
        sensors=sensors,
        cmd=cmd,
        supervisor=sup,
        state=state,
        execution_target_on=target_on,
        update_state=True,
    )
    if manual_small_mode["status"] == "confirmed_small_only":
        recommended_on_map = dict(control_chiller_on)
    terminal_comfort["manual_advice"] = build_manual_comfort_advice(
        terminal_comfort,
        _units_on_from_map(control_chiller_on),
        sensors.load_kw,
        getattr(state, "staging_forecast_2h_peak_kw", None),
        float(sup.chiller_seq.cfg.cap_kw["WCC4"]),
    )
    if not manual_small_mode["manual_review_required"]:
        save_supervisor_state(args.state_path, state)
    auxiliary_publish_fields = build_auxiliary_publish_fields(
        sensors=sensors,
        target_on=target_on,
        latest_row=latest_row,
    )
    if args.disable_publish:
        publish_skipped_reason = "publish_disabled"
    elif not publish_needed:
        publish_skipped_reason = "no_chiller_state_change"
    else:
        try:
            publish_line = build_command_publish_line(
                measurement=args.publish_measurement,
                sensors=sensors,
                cmd=cmd,
                latest_row=latest_row,
                publish_ts=sensors.ts,
            )
            fetcher.write_line_protocol(publish_line, precision="s")
        except Exception as exc:
            publish_error = str(exc)

    prediction_publish_error = None
    prediction_publish_skipped_reason = None
    prediction_publish_line = None
    if args.disable_prediction_publish:
        prediction_publish_skipped_reason = "prediction_publish_disabled"
    else:
        try:
            prediction_publish_line = build_prediction_publish_line(
                measurement=args.prediction_measurement,
                sensors=sensors,
                prediction_source=prediction_source,
                publish_ts=sensors.ts,
            )
            if prediction_publish_line is None:
                prediction_publish_skipped_reason = "missing_prediction_sequence"
            else:
                fetcher.write_line_protocol(prediction_publish_line, precision="s")
        except Exception as exc:
            prediction_publish_error = str(exc)

    chws_sp_publish_error = None
    chws_sp_publish_skipped_reason = None
    chws_sp_publish_line = None
    if args.disable_chws_sp_publish:
        chws_sp_publish_skipped_reason = "chws_sp_publish_disabled"
    else:
        try:
            chws_sp_publish_line = build_chws_sp_publish_line(
                measurement=args.chws_sp_measurement,
                sensors=sensors,
                cmd=cmd,
                field_sp_info=field_sp_info,
                publish_ts=sensors.ts,
            )
            fetcher.write_line_protocol(chws_sp_publish_line, precision="s")
        except Exception as exc:
            chws_sp_publish_error = str(exc)

    sequence_recommendation_publish_error = None
    sequence_recommendation_publish_skipped_reason = None
    sequence_recommendation_publish_line = None
    if args.disable_sequence_recommendation_publish:
        sequence_recommendation_publish_skipped_reason = "sequence_recommendation_publish_disabled"
    else:
        try:
            sequence_recommendation_publish_line = build_sequence_recommendation_publish_line(
                measurement=args.sequence_recommendation_measurement,
                sensors=sensors,
                target_on=recommended_on_map,
                publish_ts=sensors.ts,
            )
            fetcher.write_line_protocol(sequence_recommendation_publish_line, precision="s")
        except Exception as exc:
            sequence_recommendation_publish_error = str(exc)

    simulate_test_publish_error = None
    simulate_test_publish_skipped_reason = None
    simulate_test_publish_lines: List[str] = []
    simulate_test_publish_batches: List[Dict[str, Any]] = []
    try:
        simulate_test_publish_batches = build_control_target_simulate_test_publish_batches(
            measurement=args.simulate_test_measurement,
            sensors=sensors,
            cmd=cmd,
            execution_target_on=target_on,
            advisory_recommended_on=recommended_on_map,
            current_sequence=args.simulate_test_current_sequence,
            publish_ts=sensors.ts,
            pending_chiller_start=list(getattr(state, "pending_chiller_start", [])),
            sequence_demand_gap_s=args.simulate_test_sequence_demand_gap_s,
            stop_start_gap_s=args.simulate_test_stop_start_gap_s,
        )
        for batch in simulate_test_publish_batches:
            simulate_test_publish_lines.extend(list(batch.get("lines", []) or []))
    except Exception as exc:
        simulate_test_publish_error = str(exc)

    if simulate_test_publish_error is None:
        if args.disable_simulate_test_publish:
            simulate_test_publish_skipped_reason = "simulate_test_publish_disabled"
        elif simulate_test_publish_batches:
            try:
                sent_lines: List[str] = []
                for batch in simulate_test_publish_batches:
                    batch_delay_s = int(batch.get("delay_s", 0) or 0)
                    batch_lines = list(batch.get("lines", []) or [])
                    if not batch_lines:
                        continue
                    if batch_delay_s > 0:
                        sleep(batch_delay_s)
                    fetcher.write_line_protocol("\n".join(batch_lines), precision="s")
                    sent_lines.extend(batch_lines)
                simulate_test_publish_lines = sent_lines
            except Exception as exc:
                simulate_test_publish_error = str(exc)
        else:
            simulate_test_publish_skipped_reason = "no_chiller_state_change"

    load_display_snapshot = select_load_display_snapshot(history_df, window_minutes=args.window_minutes)

    output = {
        "data_time_utc": latest_row.get("datetime_utc"),
        "ts": sensors.ts,
        "bucket": args.bucket,
        "measurement": args.measurement,
        "point_source": resolved_point_source,
        "object_tag": args.object_tag,
        "value_field": args.value_field,
        "publish_measurement": args.publish_measurement,
        "prediction_measurement": args.prediction_measurement,
        "chws_sp_measurement": args.chws_sp_measurement,
        "sequence_recommendation_measurement": args.sequence_recommendation_measurement,
        "simulate_test_measurement": args.simulate_test_measurement,
        "prediction_source": prediction_source,
        "model_error": model_error,
        "prediction_24h_source": prediction_24h.get("prediction_24h_source"),
        "model_24h_error": prediction_24h.get("model_24h_error"),
        "model_24h_path": args.model_24h_path,
        "load_pred_24h_seq_kw": prediction_24h.get("load_pred_24h_seq_kw"),
        "load_pred_24h_dt_s": prediction_24h.get("load_pred_24h_dt_s"),
        "load_pred_24h_times_utc": prediction_24h.get("load_pred_24h_times_utc"),
        "load_pred_24h_peak_kw": prediction_24h.get("load_pred_24h_peak_kw"),
        "load_pred_24h_peak_time_hkt": prediction_24h.get("load_pred_24h_peak_time_hkt"),
        "load_pred_24h_input": prediction_24h.get("load_pred_24h_input"),
        "chwst_window_strategy": build_chwst_window_strategy_output(
            state,
            now_ts=sensors.ts,
        ),
        "chiller_staging_policy": build_staging_policy_output(state),
        "weather_error": weather_error,
        "weather_source": latest_row.get("weather_source"),
        "weather_station_id": latest_row.get("weather_station_id"),
        "weather_station_name": latest_row.get("weather_station_name"),
        "weather_station_distance_m": latest_row.get("weather_station_distance_m"),
        "weather_fallback_shift_h": latest_row.get("weather_fallback_shift_h"),
        "weather_cache_age_h": latest_row.get("weather_cache_age_h"),
        "weather_prediction_mode": latest_row.get("weather_prediction_mode"),
        "weather_prediction_lag_minutes": latest_row.get("weather_prediction_lag_minutes"),
        "weather_prediction_lookup_utc": latest_row.get("weather_prediction_lookup_utc"),
        "weather_prediction_lookup_latest_utc": latest_row.get("weather_prediction_lookup_latest_utc"),
        "weather_hko_page_url": latest_row.get("weather_hko_page_url"),
        "weather_hko_data_url": latest_row.get("weather_hko_data_url"),
        "weather_hko_station": latest_row.get("weather_hko_station"),
        "weather_hko_last_modified": latest_row.get("weather_hko_last_modified"),
        "weather_hko_model_time": latest_row.get("weather_hko_model_time"),
        "weather_forecast_start_utc": latest_row.get("weather_forecast_start_utc"),
        "weather_forecast_end_utc": latest_row.get("weather_forecast_end_utc"),
        "weather_temp_c": latest_row.get("temp"),
        "weather_rhum": latest_row.get("rhum"),
        "protection": protection_log,
        "pump_rotation_advice": pump_rotation_advice,
        "pump_rotation_status": pump_rotation_status,
        "cwp_rotation_advice": cwp_rotation_advice,
        "cwp_rotation_status": cwp_rotation_status,
        "publish_needed": publish_needed,
        "publish_skipped_reason": publish_skipped_reason,
        "publish_error": publish_error,
        "prediction_publish_skipped_reason": prediction_publish_skipped_reason,
        "prediction_publish_error": prediction_publish_error,
        "chws_sp_publish_skipped_reason": chws_sp_publish_skipped_reason,
        "chws_sp_publish_error": chws_sp_publish_error,
        "sequence_recommendation_publish_skipped_reason": sequence_recommendation_publish_skipped_reason,
        "sequence_recommendation_publish_error": sequence_recommendation_publish_error,
        "simulate_test_publish_skipped_reason": simulate_test_publish_skipped_reason,
        "simulate_test_publish_error": simulate_test_publish_error,
        "load_kw": sensors.load_kw,
        "terminal_comfort": terminal_comfort,
        "load_source": latest_row.get("load_source"),
        "direct_cooling_load_kw": latest_row.get("direct_cooling_load_kw"),
        "meter_total_load_kw": latest_row.get("meter_total_load_kw"),
        "backup_meter_total_load_kw": latest_row.get("backup_meter_total_load_kw"),
        **load_display_snapshot,
        "load_pred_seq_kw": sensors.load_pred_seq_kw,
        "chws_c": sensors.chws_c,
        "chwr_c": sensors.chwr_c,
        "chwr_control_quality": latest_row.get("chwr_control_quality"),
        "calculated_chwr_c": latest_row.get("calculated_chwr_c"),
        "calculated_chwr_quality": latest_row.get("calculated_chwr_quality"),
        "calculated_guest_return_c": latest_row.get("calculated_guest_return_c"),
        "calculated_hotel_return_c": latest_row.get("calculated_hotel_return_c"),
        "original_mrt_chwr_c": latest_row.get("original_mrt_chwr_c"),
        "chwr_control_source": "B4F-SCHWP-MRT",
        "field_chws_sp_c": sensors.field_chws_sp_c,
        "field_chws_sp_source": field_sp_info.get("field_chws_sp_source"),
        "field_chws_sp_loop_min_c": field_sp_info.get("field_chws_sp_loop_min_c"),
        "field_chws_sp_loop_max_c": field_sp_info.get("field_chws_sp_loop_max_c"),
        "field_chws_sp_loop_median_c": field_sp_info.get("field_chws_sp_loop_median_c"),
        "field_chws_sp_plant_chws_c": field_sp_info.get("field_chws_sp_plant_chws_c"),
        "field_chws_sp_representative_supply_c": field_sp_info.get("field_chws_sp_representative_supply_c"),
        "field_chws_sp_expected_loop_min_c": field_sp_info.get("field_chws_sp_expected_loop_min_c"),
        "field_chws_sp_previous_expected_loop_c": field_sp_info.get("field_chws_sp_previous_expected_loop_c"),
        "field_chws_sp_lower_supply_limit_c": field_sp_info.get("field_chws_sp_lower_supply_limit_c"),
        "field_chws_sp_inferred_higher_sp_c": field_sp_info.get("field_chws_sp_inferred_higher_sp_c"),
        "field_chws_sp_inferred_lower_sp_c": field_sp_info.get("field_chws_sp_inferred_lower_sp_c"),
        "field_chws_sp_changed": field_sp_info.get("field_chws_sp_changed"),
        "last_recommended_chws_sp_c": field_sp_info.get("last_recommended_chws_sp_c"),
        "field_chws_sp_loop_offset_c": field_sp_info.get("field_chws_sp_loop_offset_c"),
        "field_chws_sp_confirm_low_tolerance_c": field_sp_info.get("field_chws_sp_confirm_low_tolerance_c"),
        "field_chws_sp_confirm_high_tolerance_c": field_sp_info.get("field_chws_sp_confirm_high_tolerance_c"),
        "field_chws_sp_confirm_blocked_by_stage_change": field_sp_info.get("field_chws_sp_confirm_blocked_by_stage_change"),
        "field_chws_sp_seconds_since_stage_change": field_sp_info.get("field_chws_sp_seconds_since_stage_change"),
        "field_chws_sp_confirm_block_after_stage_change_s": field_sp_info.get("field_chws_sp_confirm_block_after_stage_change_s"),
        "field_chws_sp_temperature_inference_enabled": field_sp_info.get("field_chws_sp_temperature_inference_enabled"),
        "field_chws_sp_inference_blocked_by_high_chwr": field_sp_info.get("field_chws_sp_inference_blocked_by_high_chwr"),
        "manual_field_chws_sp_c": field_sp_info.get("manual_field_chws_sp_c"),
        "manual_field_chws_sp_effective_c": field_sp_info.get("manual_field_chws_sp_effective_c"),
        "manual_field_chws_sp_applied": field_sp_info.get("manual_field_chws_sp_applied"),
        "manual_field_chws_sp_reason": field_sp_info.get("manual_field_chws_sp_reason"),
        "manual_field_chws_sp_config_mtime": field_sp_info.get("manual_field_chws_sp_config_mtime"),
        "manual_field_chws_sp_previous_config_mtime": field_sp_info.get("manual_field_chws_sp_previous_config_mtime"),
        "manual_field_chws_sp_previous_value": field_sp_info.get("manual_field_chws_sp_previous_value"),
        "field_chws_sp_point_names": field_chws_sp_points,
        "recommended_chws_sp_c": cmd.chws_sp_c,
        "pending_chwst_target_c": getattr(state, "pending_chwst_target_c", None),
        "executable_chwst_c": cmd.chws_sp_c,
        "chwst_action_deferred_for_chiller": bool(
            getattr(state, "pending_chwst_target_c", None) is not None
            and getattr(state, "pending_chwst_executable_hold_c", None) is not None
        ),
        "chws_sp_delta_c": (
            float(cmd.chws_sp_c) - float(sensors.field_chws_sp_c)
            if cmd.chws_sp_c is not None and sensors.field_chws_sp_c is not None
            else None
        ),
        "chws_sp_action": getattr(state, "last_chws_sp_action", None),
        "chws_sp_raise_votes": getattr(state, "chws_sp_raise_votes", None),
        "chws_sp_lower_votes": getattr(state, "chws_sp_lower_votes", None),
        "last_chws_sp_change_ts": getattr(state, "last_chws_sp_change_ts", None),
        "last_chws_sp_change_source": getattr(state, "last_chws_sp_change_source", None),
        "cws_supply_c": sensors.cws_supply_c,
        "cws_return_c": sensors.cws_return_c,
        # Apply only the configured display exclusions; normally this preserves
        # every chiller's verified running state, including WCC3.
        "chiller_on": display_actual_on_map(sensors.chiller_on),
        # User-facing consumers should use these display-safe fields.
        "actual_on": _units_on_from_map(display_actual_on_map(sensors.chiller_on)),
        "actual_on_map": display_actual_on_map(sensors.chiller_on),
        "recommended_on": _units_on_from_map(recommended_on_map),
        "recommended_on_map": recommended_on_map,
        "chiller_available": sensors.chiller_available,
        "chiller_fault": sensors.chiller_fault,
        "tower_fault": sensors.tower_fault,
        "schwp_fault": {
            f"SCHWP{idx}": latest_row.get(f"SCHWP{idx}_fault")
            for idx in range(1, 7)
        },
        "schwp_available": {
            f"SCHWP{idx}": int(
                _optional_binary_value(latest_row.get(f"SCHWP{idx}_fault")) == 0
            )
            for idx in range(1, 7)
        },
        "chiller_kw": {
            chiller: latest_row.get(f"{chiller}_kw")
            for chiller in CHILLERS
            if f"{chiller}_kw" in latest_row.index
        },
        "pchwp_cmd_on": {
            f"PCHWP{idx}": latest_row.get(f"PCHWP{idx}_cmd_on")
            for idx in range(1, 7)
            if f"PCHWP{idx}_cmd_on" in latest_row.index
        },
        "pchwp_actual_on": {
            f"PCHWP{idx}": latest_row.get(f"PCHWP{idx}_actual_on")
            for idx in range(1, 7)
            if f"PCHWP{idx}_actual_on" in latest_row.index
        },
        "pchwp_big_cmd_count": latest_row.get("PCHWP_big_cmd_count"),
        "pchwp_small_cmd_count": latest_row.get("PCHWP_small_cmd_count"),
        "pchwp_big_actual_count": latest_row.get("PCHWP_big_actual_count"),
        "pchwp_small_actual_count": latest_row.get("PCHWP_small_actual_count"),
        "chiller_status_on": {
            chiller: latest_row.get(f"{chiller}_status_on")
            for chiller in CHILLERS
            if f"{chiller}_status_on" in latest_row.index
        },
        "chiller_kw_on": {
            chiller: latest_row.get(f"{chiller}_kw_on")
            for chiller in CHILLERS
            if f"{chiller}_kw_on" in latest_row.index
        },
        "chiller_status_kw_on": {
            chiller: latest_row.get(f"{chiller}_status_kw_on")
            for chiller in CHILLERS
            if f"{chiller}_status_kw_on" in latest_row.index
        },
        "chiller_pchwp_inferred_on": {
            chiller: latest_row.get(f"{chiller}_pchwp_inferred_on")
            for chiller in CHILLERS
            if f"{chiller}_pchwp_inferred_on" in latest_row.index
        },
        "loops": {
            zone: {
                "supply_c": latest_row.get(f"{zone}_supply_c"),
                "return_c": latest_row.get(f"{zone}_return_c"),
            }
            for zone in ZONE_FLOW_POINTS
        },
        "loop_history": build_loop_history(history_df, hours=12),
        "command": {
            "chiller_start": cmd.chiller_start,
            "chiller_stop": cmd.chiller_stop,
            "chws_sp_c": cmd.chws_sp_c,
            "pending_chwst_target_c": getattr(state, "pending_chwst_target_c", None),
            "executable_chwst_c": cmd.chws_sp_c,
            "chwst_action_deferred_for_chiller": bool(
                getattr(state, "pending_chwst_target_c", None) is not None
                and getattr(state, "pending_chwst_executable_hold_c", None) is not None
            ),
            "field_chws_sp_c": sensors.field_chws_sp_c,
            "field_chws_sp_source": field_sp_info.get("field_chws_sp_source"),
            "field_chws_sp_loop_min_c": field_sp_info.get("field_chws_sp_loop_min_c"),
            "field_chws_sp_loop_max_c": field_sp_info.get("field_chws_sp_loop_max_c"),
            "field_chws_sp_loop_median_c": field_sp_info.get("field_chws_sp_loop_median_c"),
            "field_chws_sp_plant_chws_c": field_sp_info.get("field_chws_sp_plant_chws_c"),
            "field_chws_sp_representative_supply_c": field_sp_info.get("field_chws_sp_representative_supply_c"),
            "field_chws_sp_expected_loop_min_c": field_sp_info.get("field_chws_sp_expected_loop_min_c"),
            "field_chws_sp_previous_expected_loop_c": field_sp_info.get("field_chws_sp_previous_expected_loop_c"),
            "field_chws_sp_lower_supply_limit_c": field_sp_info.get("field_chws_sp_lower_supply_limit_c"),
            "field_chws_sp_inferred_higher_sp_c": field_sp_info.get("field_chws_sp_inferred_higher_sp_c"),
            "field_chws_sp_inferred_lower_sp_c": field_sp_info.get("field_chws_sp_inferred_lower_sp_c"),
            "last_recommended_chws_sp_c": field_sp_info.get("last_recommended_chws_sp_c"),
            "manual_field_chws_sp_applied": field_sp_info.get("manual_field_chws_sp_applied"),
            "manual_field_chws_sp_reason": field_sp_info.get("manual_field_chws_sp_reason"),
            "field_chws_sp_confirm_blocked_by_stage_change": field_sp_info.get("field_chws_sp_confirm_blocked_by_stage_change"),
            "field_chws_sp_seconds_since_stage_change": field_sp_info.get("field_chws_sp_seconds_since_stage_change"),
            "field_chws_sp_temperature_inference_enabled": field_sp_info.get("field_chws_sp_temperature_inference_enabled"),
            "field_chws_sp_inference_blocked_by_high_chwr": field_sp_info.get("field_chws_sp_inference_blocked_by_high_chwr"),
            "chws_sp_action": getattr(state, "last_chws_sp_action", None),
            "target_on": target_on,
            "recommended_on": _units_on_from_map(recommended_on_map),
            "recommended_on_map": recommended_on_map,
            "auxiliary": auxiliary_publish_fields,
            "notes": cmd.notes,
        },
    }
    if publish_line is not None:
        output["publish_line_preview"] = publish_line
    if prediction_publish_line is not None:
        output["prediction_publish_line_preview"] = prediction_publish_line
    if chws_sp_publish_line is not None:
        output["chws_sp_publish_line_preview"] = chws_sp_publish_line
    if sequence_recommendation_publish_line is not None:
        output["sequence_recommendation_publish_line_preview"] = sequence_recommendation_publish_line
    if simulate_test_publish_lines:
        output["simulate_test_publish_line_previews"] = simulate_test_publish_lines
    if simulate_test_publish_batches:
        output["simulate_test_publish_batches"] = simulate_test_publish_batches

    if shadow_pre_step_state is not None and not manual_small_mode["manual_review_required"]:
        try:
            record_shadow_capacity_for_online(
                supervisor=sup,
                pre_step_state=shadow_pre_step_state,
                sensors=sensors,
                live_command=cmd,
                dt_s=args.dt_s,
            )
        except Exception as exc:
            print(
                "capacity_shadow_comparison: nonfatal failure "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    output_path = Path(args.output_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, indent=2, ensure_ascii=False, default=str))
    append_recommendation_history(args.recommendation_history_path, output)
    print(json.dumps(output, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
