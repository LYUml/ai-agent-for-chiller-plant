"""Fetch and plot one HKT day of three-zone chilled-water temperatures."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_BUCKET = ""
DEFAULT_MEASUREMENT = "bacnet_points"
DEFAULT_OBJECT_TAG = "object_name"
DEFAULT_VALUE_FIELD = "present_value"
DEFAULT_TOKEN = ""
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

ZONE_LABELS = {
    "guest": "Guest loop (9/F–28/F)",
    "hotel": "Hotel loop (B4/F–8/F)",
    "school": "School loop (B4/F–8/F)",
}
ZONE_COLORS = {"guest": "#1f77b4", "hotel": "#ff7f0e", "school": "#2ca02c"}


def _hkt_day_bounds(day: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    start = pd.Timestamp(day).tz_localize("Asia/Hong_Kong")
    return start, start + pd.Timedelta(days=1)


def prepare_zone_temperature_data(raw: pd.DataFrame, day: str) -> pd.DataFrame:
    """Align raw points to a complete 15-minute HKT grid and reconstruct return temperatures."""

    start, stop = _hkt_day_bounds(day)
    index = pd.date_range(start=start, end=stop, freq="15min", inclusive="left")
    result = pd.DataFrame({"time_hkt": index})
    if raw.empty or "_time" not in raw.columns:
        for zone in ZONE_LABELS:
            result[f"{zone}_supply_c"] = math.nan
            result[f"{zone}_return_c"] = math.nan
        return result

    work = raw.copy()
    work["time_hkt"] = pd.to_datetime(work["_time"], utc=True, errors="coerce").dt.tz_convert(
        "Asia/Hong_Kong"
    )
    work = work.dropna(subset=["time_hkt"]).set_index("time_hkt").sort_index()
    work = work.reindex(index)

    for zone in ZONE_LABELS:
        supply_name = ZONE_SUPPLY_TEMP_POINTS[zone]
        delta_name = ZONE_DELTA_T_POINTS[zone]
        supply = pd.to_numeric(
            work[supply_name] if supply_name in work else pd.Series(math.nan, index=index),
            errors="coerce",
        )
        delta_t = pd.to_numeric(
            work[delta_name] if delta_name in work else pd.Series(math.nan, index=index),
            errors="coerce",
        )
        result[f"{zone}_supply_c"] = supply.to_numpy()
        result[f"{zone}_return_c"] = (supply + delta_t.abs()).to_numpy()
    return result


def temperature_axis_limits(values) -> tuple[float, float]:
    numeric = pd.to_numeric(pd.Series(list(values)), errors="coerce").dropna()
    if numeric.empty:
        return 5.0, 15.0
    lower = float(math.floor(numeric.min() / 5.0) * 5.0)
    upper = float(math.ceil(numeric.max() / 5.0) * 5.0)
    if lower == upper:
        lower -= 5.0
        upper += 5.0
    return lower, upper


def build_flux(bucket: str, measurement: str, day: str) -> str:
    start, stop = _hkt_day_bounds(day)
    names = sorted(set(ZONE_SUPPLY_TEMP_POINTS.values()) | set(ZONE_DELTA_T_POINTS.values()))
    return f'''from(bucket: {json.dumps(bucket)})
  |> range(start: {start.tz_convert("UTC").isoformat()}, stop: {stop.tz_convert("UTC").isoformat()})
  |> filter(fn: (r) => r._measurement == {json.dumps(measurement)})
  |> filter(fn: (r) => contains(value: r._field, set: {json.dumps(names)}))
  |> aggregateWindow(every: 15m, fn: mean, createEmpty: false, timeSrc: "_start")
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
'''


def fetch_raw(day: str, url: str, token: str, org: str, bucket: str, measurement: str) -> pd.DataFrame:
    from influxdb_client import InfluxDBClient

    flux = build_flux(bucket, measurement, day)
    with InfluxDBClient(url=url, token=token, org=org, timeout=30_000) as client:
        result = client.query_api().query_data_frame(query=flux, org=org)
    if isinstance(result, list):
        frames = [item for item in result if isinstance(item, pd.DataFrame) and not item.empty]
        return pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
    return result if isinstance(result, pd.DataFrame) else pd.DataFrame(result)


def plot_zone_temperatures(data: pd.DataFrame, day: str, output: Path) -> None:
    fig, ax = plt.subplots(figsize=(14, 6))
    for zone, label in ZONE_LABELS.items():
        color = ZONE_COLORS[zone]
        ax.plot(
            data["time_hkt"], data[f"{zone}_supply_c"], label=f"{label} supply",
            color=color, linewidth=2.0, marker="o", markersize=3,
        )
        ax.plot(
            data["time_hkt"], data[f"{zone}_return_c"], label=f"{label} return",
            color=color, linewidth=2.0, linestyle="--", marker="o", markersize=3,
        )

    temp_columns = [c for c in data.columns if c.endswith("_c")]
    lower, upper = temperature_axis_limits(data[temp_columns].to_numpy().ravel())
    start, stop = _hkt_day_bounds(day)
    ax.set_title(f"Three-loop chilled water supply and return temperatures | {day} HKT")
    ax.set_ylabel("Temperature (°C)")
    ax.set_xlabel("Time (Hong Kong)")
    ax.set_xlim(start, stop)
    ax.set_ylim(lower, upper)
    ax.xaxis.set_major_locator(mdates.HourLocator(byhour=range(0, 25, 3), tz="Asia/Hong_Kong"))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz="Asia/Hong_Kong"))
    ax.grid(True, alpha=0.3)
    ax.legend(loc="best", ncol=2)
    fig.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=160, bbox_inches="tight")
    plt.close(fig)


def write_audit(data: pd.DataFrame, output: Path, day: str) -> None:
    rows = []
    expected = len(data)
    for zone in ZONE_LABELS:
        for signal in ("supply", "return"):
            column = f"{zone}_{signal}_c"
            count = int(data[column].notna().sum())
            rows.append(
                {
                    "date_hkt": day,
                    "zone": zone,
                    "signal": signal,
                    "column": column,
                    "sample_count": count,
                    "expected_sample_count": expected,
                    "completeness_ratio": count / expected if expected else 0.0,
                    "source": "InfluxDB hotelicon_TEST/bacnet_points, 15min mean",
                    "return_formula": "supply_c + abs(delta_t_c)" if signal == "return" else "measured supply point",
                }
            )
    pd.DataFrame(rows).to_csv(output, index=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, help="HKT calendar date, YYYY-MM-DD")
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    raw = fetch_raw(
        args.date,
        os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL),
        os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN),
        os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG),
        os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET),
        os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_MEASUREMENT),
    )
    data = prepare_zone_temperature_data(raw, args.date)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    data.to_csv(args.output_dir / "zone_supply_return_temperature_data.csv", index=False)
    write_audit(data, args.output_dir / "self_check_audit.csv", args.date)
    plot_zone_temperatures(data, args.date, args.output_dir / "zone_supply_return_temperature_24h.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
