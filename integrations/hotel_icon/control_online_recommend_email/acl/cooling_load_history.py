from __future__ import annotations

import argparse
import json
import os
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import pandas as pd
import requests

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = CURRENT_DIR / "runtime" / "acl" / "online"

DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_BUCKET = ""
DEFAULT_TOKEN = ""
DEFAULT_MEASUREMENT = "bacnet_points"

CHW_LOAD_KW_PER_LPS_C = 4.186
PRIMARY_TOTAL_LOAD_POINT = "B4F-CH-TOTKW"
BACKUP_TOTAL_LOAD_POINT = "Hotel icon Point Transfer NEW:TOTKW"

GUEST_FLOW_POINT = "EM1-9F-28F-GUEST-FLOWRATE"
HOTEL_FLOW_POINT = "EM2-B4F-8F-HOTEL-FLOWRATE"
SCHOOL_FLOW_POINT = "EM3-B4F-8F-SCHOOL-FLOWRATE"
GUEST_DELTA_T_POINT = "EM1-9F-28F-GUEST-DT"
HOTEL_DELTA_T_POINT = "EM2-B4F-8F-HOTEL-DT"
SCHOOL_DELTA_T_POINT = "EM3-B4F-8F-SCHOOL-DT"

ZONE_PAIRS = [
    ("guest", GUEST_FLOW_POINT, GUEST_DELTA_T_POINT),
    ("hotel", HOTEL_FLOW_POINT, HOTEL_DELTA_T_POINT),
    ("school", SCHOOL_FLOW_POINT, SCHOOL_DELTA_T_POINT),
]
RAW_LOAD_POINTS = sorted(
    {
        PRIMARY_TOTAL_LOAD_POINT,
        BACKUP_TOTAL_LOAD_POINT,
        GUEST_FLOW_POINT,
        HOTEL_FLOW_POINT,
        SCHOOL_FLOW_POINT,
        GUEST_DELTA_T_POINT,
        HOTEL_DELTA_T_POINT,
        SCHOOL_DELTA_T_POINT,
    }
)


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except Exception:
        return None


def _positive_or_none(value: Any) -> float | None:
    numeric = _safe_float(value)
    if numeric is None or numeric <= 0:
        return None
    return numeric


def _datetime_series(raw: pd.DataFrame) -> pd.Series:
    if "datetime_utc" in raw.columns:
        return pd.to_datetime(raw["datetime_utc"], utc=True, errors="coerce")
    if "_time" in raw.columns:
        return pd.to_datetime(raw["_time"], utc=True, errors="coerce")
    raise ValueError("raw frame must contain datetime_utc or _time")


def _direct_zone_load(row: pd.Series) -> tuple[float | None, int]:
    loads: list[float] = []
    for _, flow_point, dt_point in ZONE_PAIRS:
        flow = _positive_or_none(row.get(flow_point))
        delta_t = _safe_float(row.get(dt_point))
        if flow is None or delta_t is None:
            continue
        loads.append(max(0.0, flow * abs(delta_t) * CHW_LOAD_KW_PER_LPS_C))
    if not loads:
        return None, 0
    return float(sum(loads)), len(loads)


def build_15min_cooling_load_frame(
    raw_frame: pd.DataFrame,
    *,
    freq: str = "15min",
    min_load_kw: float = 0.0,
    max_load_kw: float = 20000.0,
) -> pd.DataFrame:
    if raw_frame.empty:
        return pd.DataFrame(
            columns=[
                "datetime_utc",
                "load_kw",
                "load_source",
                "quality_flag",
                "direct_cooling_load_kw",
                "zone_pair_count",
                "meter_total_load_kw",
                "backup_meter_total_load_kw",
            ]
        )

    raw = raw_frame.copy()
    raw["datetime_utc"] = _datetime_series(raw)
    raw = raw.dropna(subset=["datetime_utc"]).sort_values("datetime_utc")
    value_cols = [col for col in RAW_LOAD_POINTS if col in raw.columns]
    for col in value_cols:
        raw[col] = pd.to_numeric(raw[col], errors="coerce")
    if value_cols:
        raw = raw.set_index("datetime_utc")[value_cols].resample(freq).last().reset_index()
    else:
        raw = raw[["datetime_utc"]].drop_duplicates()

    rows: list[dict[str, Any]] = []
    for _, row in raw.iterrows():
        direct_load, zone_pair_count = _direct_zone_load(row)
        primary = _positive_or_none(row.get(PRIMARY_TOTAL_LOAD_POINT))
        backup = _positive_or_none(row.get(BACKUP_TOTAL_LOAD_POINT))
        if direct_load is not None:
            load_kw = direct_load
            source = "direct_zone_flow_dt"
        elif primary is not None:
            load_kw = primary
            source = "meter_total_kw_primary"
        elif backup is not None:
            load_kw = backup
            source = "meter_total_kw_backup"
        else:
            load_kw = None
            source = "missing"

        if load_kw is None:
            quality = "missing"
        elif load_kw < min_load_kw or load_kw > max_load_kw:
            quality = "out_of_range"
        else:
            quality = "ok"

        rows.append(
            {
                "datetime_utc": pd.Timestamp(row["datetime_utc"]).isoformat(),
                "load_kw": load_kw,
                "load_source": source,
                "quality_flag": quality,
                "direct_cooling_load_kw": direct_load,
                "zone_pair_count": int(zone_pair_count),
                "meter_total_load_kw": primary,
                "backup_meter_total_load_kw": backup,
            }
        )
    return pd.DataFrame(rows)


def coverage_audit(
    load_frame: pd.DataFrame,
    *,
    start_utc: pd.Timestamp,
    end_utc: pd.Timestamp,
    min_coverage_ratio: float = 0.7,
) -> dict[str, Any]:
    start = pd.Timestamp(start_utc).tz_convert("UTC") if pd.Timestamp(start_utc).tzinfo else pd.Timestamp(start_utc).tz_localize("UTC")
    end = pd.Timestamp(end_utc).tz_convert("UTC") if pd.Timestamp(end_utc).tzinfo else pd.Timestamp(end_utc).tz_localize("UTC")
    work = load_frame.copy()
    if work.empty:
        subset = work
    else:
        work["datetime_utc"] = pd.to_datetime(work["datetime_utc"], utc=True, errors="coerce")
        subset = work[(work["datetime_utc"] >= start) & (work["datetime_utc"] <= end)]

    expected = int((end - start).total_seconds() // (15 * 60)) + 1
    valid_mask = (
        pd.to_numeric(subset.get("load_kw", pd.Series(dtype=float)), errors="coerce").notna()
        & subset.get("quality_flag", pd.Series(dtype=str)).astype(str).eq("ok")
    )
    valid_count = int(valid_mask.sum())
    source_counts = subset.get("load_source", pd.Series(dtype=str)).fillna("missing").astype(str).value_counts().to_dict()
    audit: dict[str, Any] = {
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "expected_15min_count": expected,
        "sample_count": int(len(subset)),
        "valid_sample_count": valid_count,
        "coverage_ratio": float(valid_count / expected) if expected else 0.0,
        "ready_for_24h_training_labels": bool(expected > 0 and valid_count / expected >= min_coverage_ratio),
    }
    for source, count in sorted(source_counts.items()):
        audit[f"source_{source}_count"] = int(count)
    return audit


def _to_utc_timestamp(value: Any) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def selected_windows_required_range(
    selected_windows_path: str | Path,
    *,
    history_hours: int = 6,
    horizon_hours: int = 24,
) -> tuple[pd.Timestamp, pd.Timestamp]:
    selected_path = Path(selected_windows_path)
    if not selected_path.exists():
        raise FileNotFoundError(selected_path)
    selected = pd.read_csv(selected_path)
    if "selected_for_update" in selected.columns:
        selected = selected[selected["selected_for_update"].astype(str).str.lower().isin(["true", "1", "yes"])]
    starts = pd.to_datetime(selected.get("start_utc"), utc=True, errors="coerce").dropna()
    ends = pd.to_datetime(selected.get("end_utc"), utc=True, errors="coerce").dropna()
    if starts.empty or ends.empty:
        raise ValueError("selected windows file has no selected start_utc/end_utc rows")
    return (
        pd.Timestamp(starts.min()).tz_convert("UTC") - pd.Timedelta(hours=history_hours),
        pd.Timestamp(ends.max()).tz_convert("UTC") + pd.Timedelta(hours=horizon_hours),
    )


def fetch_influx_bacnet_frame(
    *,
    start_utc: pd.Timestamp,
    end_utc: pd.Timestamp,
    influx_url: str = DEFAULT_INFLUX_URL,
    influx_org: str = DEFAULT_INFLUX_ORG,
    influx_bucket: str = DEFAULT_BUCKET,
    influx_token: str = DEFAULT_TOKEN,
    influx_measurement: str = DEFAULT_MEASUREMENT,
    points: list[str] | None = None,
    aggregate_every: str = "15m",
    timeout_s: int = 60,
) -> pd.DataFrame:
    names = sorted(set(points or RAW_LOAD_POINTS))
    quoted = json.dumps(names, ensure_ascii=False)
    flux = f"""
from(bucket: "{influx_bucket}")
  |> range(start: {_to_utc_timestamp(start_utc).isoformat()}, stop: {_to_utc_timestamp(end_utc).isoformat()})
  |> filter(fn: (r) => r._measurement == "{influx_measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted}))
  |> aggregateWindow(every: {aggregate_every}, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
    response = requests.post(
        f"{influx_url.rstrip('/')}/api/v2/query",
        params={"org": influx_org},
        headers={
            "Authorization": f"Token {influx_token}",
            "Accept": "application/csv",
            "Content-Type": "application/vnd.flux",
        },
        data=flux.encode("utf-8"),
        timeout=timeout_s,
    )
    response.raise_for_status()
    df = pd.read_csv(StringIO(response.text), comment="#")
    drop_cols = [col for col in df.columns if col in {"result", "table"} or str(col).startswith("Unnamed:")]
    df = df.drop(columns=drop_cols)
    if df.empty:
        return pd.DataFrame(columns=["_time", *names])
    return df.loc[:, ~df.columns.duplicated()].copy()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, sort_keys=True, default=str)
        handle.write("\n")


def build_and_write_cooling_load_history(
    *,
    raw_frame: pd.DataFrame,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    start_utc: pd.Timestamp,
    end_utc: pd.Timestamp,
    min_coverage_ratio: float = 0.7,
    append_existing: bool = False,
) -> dict[str, Any]:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    history = build_15min_cooling_load_frame(raw_frame)
    history_path = out_dir / "o_acl_15min_cooling_load_history.csv"
    if append_existing and history_path.exists():
        try:
            existing = pd.read_csv(history_path)
        except pd.errors.EmptyDataError:
            existing = pd.DataFrame()
        if not existing.empty:
            history = pd.concat([existing, history], ignore_index=True, sort=False)
            history["datetime_utc"] = pd.to_datetime(history["datetime_utc"], utc=True, errors="coerce")
            history = history.dropna(subset=["datetime_utc"]).sort_values("datetime_utc")
            history = history.drop_duplicates("datetime_utc", keep="last")
            history["datetime_utc"] = history["datetime_utc"].map(lambda value: value.isoformat())
    audit = coverage_audit(
        history,
        start_utc=pd.Timestamp(start_utc),
        end_utc=pd.Timestamp(end_utc),
        min_coverage_ratio=min_coverage_ratio,
    )
    status = {
        "status": "ok" if audit["sample_count"] > 0 else "empty",
        "history_rows": int(len(history)),
        "raw_rows": int(len(raw_frame)),
        "history_path": str(history_path),
        "audit_path": str(out_dir / "o_acl_15min_cooling_load_audit.csv"),
        "coverage_ratio": audit["coverage_ratio"],
        "ready_for_24h_training_labels": audit["ready_for_24h_training_labels"],
    }
    history.to_csv(history_path, index=False)
    pd.DataFrame([audit]).to_csv(out_dir / "o_acl_15min_cooling_load_audit.csv", index=False)
    _write_json(out_dir / "o_acl_15min_cooling_load_status.json", status)
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build O-ACL 15min cooling-load history artifacts.")
    parser.add_argument("--start-utc", default=None)
    parser.add_argument("--end-utc", default=None)
    parser.add_argument("--selected-windows", default=str(CURRENT_DIR / "runtime" / "acl" / "selected_windows.csv"))
    parser.add_argument("--history-hours", type=int, default=6)
    parser.add_argument("--horizon-hours", type=int, default=24)
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--append-existing", action="store_true")
    parser.add_argument("--influx-url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--influx-org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--influx-bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET))
    parser.add_argument("--influx-token", default=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN))
    parser.add_argument("--influx-measurement", default=os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_MEASUREMENT))
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.start_utc and args.end_utc:
        start = _to_utc_timestamp(args.start_utc)
        end = _to_utc_timestamp(args.end_utc)
    else:
        start, end = selected_windows_required_range(
            args.selected_windows,
            history_hours=args.history_hours,
            horizon_hours=args.horizon_hours,
        )
    raw = fetch_influx_bacnet_frame(
        start_utc=start,
        end_utc=end,
        influx_url=args.influx_url,
        influx_org=args.influx_org,
        influx_bucket=args.influx_bucket,
        influx_token=args.influx_token,
        influx_measurement=args.influx_measurement,
    )
    result = build_and_write_cooling_load_history(
        raw_frame=raw,
        output_dir=args.output_dir,
        start_utc=start,
        end_utc=end,
        append_existing=bool(args.append_existing),
    )
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
