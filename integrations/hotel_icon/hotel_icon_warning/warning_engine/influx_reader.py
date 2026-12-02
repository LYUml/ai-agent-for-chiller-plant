from __future__ import annotations

import json
from io import StringIO
from typing import Sequence

import pandas as pd
from pandas.errors import EmptyDataError
import requests

from warning_engine.config import build_raw_point_list
from warning_engine.models import WarningEngineConfig


class WarningEngineInfluxReader:
    """通用 warning engine 使用的轻量 InfluxDB CSV 读取器。"""

    def __init__(self, *, base_url: str, token: str, bucket: str, org: str, timeout_s: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.bucket = bucket
        self.org = org
        self.timeout_s = int(timeout_s)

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
        measurement: str,
        every: str,
        point_source: str,
        object_tag: str = "object_name",
        value_field: str = "present_value",
    ) -> pd.DataFrame:
        quoted_names = json.dumps(list(dict.fromkeys(point_names)), ensure_ascii=False)
        # 有些项目把点位名存在 field，有些项目把点位名存在 object_name tag。
        if point_source == "field":
            flux = f'''
from(bucket: "{self.bucket}")
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted_names}))
  |> aggregateWindow(every: {every}, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
'''
        else:
            flux = f'''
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
'''
        return self.query_csv(flux)


def build_point_query_list(config: WarningEngineConfig) -> list[str]:
    return build_raw_point_list(config)


def wide_influx_frame_to_raw_long(raw_frame: pd.DataFrame) -> pd.DataFrame:
    """把 Influx pivot 后的宽表转换成 mapper 使用的原始 long-form 数据。"""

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
