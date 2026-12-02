from __future__ import annotations

import json
import os
from io import StringIO
from typing import Any, Dict, Iterable, List, Sequence

import pandas as pd
from pandas.errors import EmptyDataError
import requests


DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_BUCKET = ""
DEFAULT_TOKEN = ""
DEFAULT_MEASUREMENT = "bacnet_points"
DEFAULT_OBJECT_TAG = "object_name"
DEFAULT_VALUE_FIELD = "present_value"


class WarningInfluxReader:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        bucket: str,
        org: str,
        timeout_s: int = 60,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.bucket = bucket
        self.org = org
        self.timeout_s = int(timeout_s)

    @classmethod
    def from_env(cls) -> "WarningInfluxReader":
        return cls(
            base_url=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL),
            token=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN),
            bucket=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET),
            org=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG),
        )

    def query_csv(self, flux: str) -> pd.DataFrame:
        response = requests.post(
            f"{self.base_url}/api/v2/query",
            params={"org": self.org},
            headers={
                "Authorization": f"Token {self.token}",
                "Accept": "application/csv",
                "Content-Type": "application/vnd.flux",
            },
            data=flux.encode("utf-8"),
            timeout=self.timeout_s,
        )
        response.raise_for_status()
        if not response.text.strip():
            return pd.DataFrame()
        try:
            df = pd.read_csv(StringIO(response.text), comment="#")
        except EmptyDataError:
            return pd.DataFrame()
        drop_cols = [col for col in df.columns if col in {"result", "table"} or str(col).startswith("Unnamed:")]
        return df.drop(columns=drop_cols)

    def read_points(
        self,
        *,
        start: str,
        stop: str,
        point_names: Sequence[str],
        measurement: str = DEFAULT_MEASUREMENT,
        object_tag: str = DEFAULT_OBJECT_TAG,
        value_field: str = DEFAULT_VALUE_FIELD,
        every: str = "1m",
        point_source: str = "tag",
    ) -> pd.DataFrame:
        quoted_names = json.dumps(list(dict.fromkeys(point_names)), ensure_ascii=False)
        if point_source == "field":
            flux = f"""
from(bucket: "{self.bucket}")
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted_names}))
  |> aggregateWindow(every: {every}, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
        else:
            flux = f"""
from(bucket: "{self.bucket}")
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => r._field == "{value_field}")
  |> filter(fn: (r) => exists r.{object_tag})
  |> filter(fn: (r) => contains(value: r.{object_tag}, set: {quoted_names}))
  |> aggregateWindow(every: {every}, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "{object_tag}", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["{object_tag}"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
        return self.query_csv(flux)


def fetch_warning_point_history_from_influx(
    *,
    reader: WarningInfluxReader,
    config: Dict[str, Any],
    start_utc: str,
    stop_utc: str,
    every: str = "1m",
    measurement: str = DEFAULT_MEASUREMENT,
    object_tag: str = DEFAULT_OBJECT_TAG,
    value_field: str = DEFAULT_VALUE_FIELD,
    point_source: str = "tag",
) -> pd.DataFrame:
    raw = reader.read_points(
        start=start_utc,
        stop=stop_utc,
        point_names=build_warning_point_list(config),
        measurement=measurement,
        object_tag=object_tag,
        value_field=value_field,
        every=every,
        point_source=point_source,
    )
    return wide_influx_frame_to_warning_long(raw)


def build_warning_point_list(config: Dict[str, Any]) -> List[str]:
    points: List[str] = []
    for group_points in config.get("point_groups", {}).values():
        points.extend(str(point) for point in group_points)
    for zone in config.get("zones", {}).values():
        points.extend(str(point) for point in zone.values())
    for equipment in config.get("equipment", {}).values():
        points.append(str(equipment["status"]))
        points.extend(str(point) for point in equipment.get("kw", []))
        points.append(str(equipment["valve"]))
    return list(dict.fromkeys(point for point in points if point))


def wide_influx_frame_to_warning_long(raw_frame: pd.DataFrame) -> pd.DataFrame:
    if raw_frame.empty:
        return pd.DataFrame(columns=["datetime_utc", "object_name", "present_value"])

    time_col = "_time" if "_time" in raw_frame.columns else "datetime_utc"
    if time_col not in raw_frame.columns:
        raise ValueError("Influx frame must include _time or datetime_utc column")

    drop_cols = {"result", "table", "_start", "_stop", "_measurement", "_field"}
    value_cols = [
        col
        for col in raw_frame.columns
        if col not in drop_cols and col != time_col and not str(col).startswith("Unnamed:")
    ]
    if not value_cols:
        return pd.DataFrame(columns=["datetime_utc", "object_name", "present_value"])

    long = raw_frame[[time_col, *value_cols]].melt(
        id_vars=[time_col],
        value_vars=value_cols,
        var_name="object_name",
        value_name="present_value",
    )
    long = long.rename(columns={time_col: "datetime_utc"})
    long["datetime_utc"] = pd.to_datetime(long["datetime_utc"], utc=True, errors="coerce")
    long["present_value"] = pd.to_numeric(long["present_value"], errors="coerce")
    long = long.dropna(subset=["datetime_utc", "object_name", "present_value"])
    return long[["datetime_utc", "object_name", "present_value"]].sort_values("datetime_utc").reset_index(drop=True)
