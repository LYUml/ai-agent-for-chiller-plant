from __future__ import annotations

import json
import re
from io import StringIO
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import requests

from control_online_recommend_email import train_load_models as training


DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[1] / "runtime" / "acl" / "all_history" / "influx_cache" / "load_15min"

FetchFunc = Callable[..., pd.DataFrame]


def _utc_ts(value: Any) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def chunk_windows(start_utc: Any, end_utc: Any, *, chunk_days: int = 7) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    start = _utc_ts(start_utc)
    end = _utc_ts(end_utc)
    if end <= start:
        return []
    step = pd.Timedelta(days=max(int(chunk_days), 1))
    chunks: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + step, end)
        chunks.append((cursor, nxt))
        cursor = nxt
    return chunks


def _stamp(ts: pd.Timestamp) -> str:
    return _utc_ts(ts).strftime("%Y%m%dT%H%M%SZ")


def cache_chunk_path(cache_dir: str | Path, start_utc: Any, end_utc: Any) -> Path:
    return Path(cache_dir) / f"load_{_stamp(_utc_ts(start_utc))}_{_stamp(_utc_ts(end_utc))}.csv"


def _flux_time(ts: Any) -> str:
    return _utc_ts(ts).isoformat().replace("+00:00", "Z")


def fetch_influx_load_chunk(
    *,
    start_utc: Any,
    end_utc: Any,
    influx_url: str = training.DEFAULT_INFLUX_URL,
    influx_org: str = training.DEFAULT_INFLUX_ORG,
    influx_bucket: str = training.DEFAULT_BUCKET,
    influx_token: str = training.DEFAULT_TOKEN,
    influx_measurement: str = training.DEFAULT_MEASUREMENT,
    primary_load_point: str = training.DEFAULT_PRIMARY_LOAD_POINT,
    backup_load_point: str = training.DEFAULT_BACKUP_LOAD_POINT,
    timeout_s: int = 60,
) -> pd.DataFrame:
    points = [primary_load_point, backup_load_point]
    quoted = json.dumps(points)
    flux = f"""
from(bucket: "{influx_bucket}")
  |> range(start: {_flux_time(start_utc)}, stop: {_flux_time(end_utc)})
  |> filter(fn: (r) => r._measurement == "{influx_measurement}")
  |> filter(fn: (r) => contains(value: r._field, set: {quoted}))
  |> aggregateWindow(every: 15m, fn: last, createEmpty: false)
  |> keep(columns: ["_time", "_field", "_value"])
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
"""
    response = requests.post(
        f"{str(influx_url).rstrip('/')}/api/v2/query",
        params={"org": influx_org},
        headers={
            "Authorization": f"Token {influx_token}",
            "Accept": "application/csv",
            "Content-Type": "application/vnd.flux",
        },
        data=flux.encode("utf-8"),
        timeout=int(timeout_s),
    )
    response.raise_for_status()
    try:
        df = pd.read_csv(StringIO(response.text), comment="#")
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "source"])
    if df.empty:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "source"])
    drop_cols = [col for col in df.columns if col in {"result", "table"} or str(col).startswith("Unnamed:")]
    df = df.drop(columns=drop_cols)
    df["datetime_utc"] = pd.to_datetime(df["_time"], utc=True, errors="coerce")
    primary = pd.to_numeric(df.get(primary_load_point), errors="coerce")
    backup = pd.to_numeric(df.get(backup_load_point), errors="coerce")
    out = pd.DataFrame(
        {
            "datetime_utc": df["datetime_utc"],
            "load_kw": primary.combine_first(backup),
            "source": "influx",
        }
    )
    return out.dropna(subset=["datetime_utc", "load_kw"]).sort_values("datetime_utc").reset_index(drop=True)


def _read_manifest(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _write_manifest(cache_dir: Path, rows: list[dict[str, Any]]) -> pd.DataFrame:
    manifest_path = cache_dir / "cache_manifest.csv"
    existing = _read_manifest(manifest_path)
    new = pd.DataFrame(rows)
    if existing.empty:
        out = new
    else:
        out = pd.concat([existing, new], ignore_index=True, sort=False)
        out = out.drop_duplicates(subset=["chunk_start_utc", "chunk_end_utc"], keep="last")
    if not out.empty:
        out = out.sort_values(["chunk_start_utc", "chunk_end_utc"]).reset_index(drop=True)
    out.to_csv(manifest_path, index=False)
    return out


def _is_successful_existing(path: Path) -> bool:
    if not path.exists() or path.stat().st_size <= 0:
        return False
    try:
        frame = pd.read_csv(path, nrows=1)
    except Exception:
        return False
    return {"datetime_utc", "load_kw", "source"}.issubset(set(frame.columns))


def refresh_influx_load_cache(
    *,
    start_utc: Any,
    end_utc: Any,
    cache_dir: str | Path = DEFAULT_CACHE_DIR,
    chunk_days: int = 7,
    force: bool = False,
    fetcher: FetchFunc = fetch_influx_load_chunk,
    timeout_s: int = 60,
    **fetch_kwargs: Any,
) -> dict[str, Any]:
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    ok_chunks = 0
    failed_chunks = 0
    skipped_chunks = 0
    for start, end in chunk_windows(start_utc, end_utc, chunk_days=chunk_days):
        out_path = cache_chunk_path(root, start, end)
        if not force and _is_successful_existing(out_path):
            skipped_chunks += 1
            rows.append(
                {
                    "chunk_start_utc": start.isoformat(),
                    "chunk_end_utc": end.isoformat(),
                    "status": "ok",
                    "row_count": int(len(pd.read_csv(out_path, usecols=["datetime_utc"]))),
                    "path": str(out_path),
                    "error_message": "",
                }
            )
            continue
        try:
            frame = fetcher(start_utc=start, end_utc=end, timeout_s=timeout_s, **fetch_kwargs)
            frame = normalize_load_frame(frame)
            frame.to_csv(out_path, index=False)
            ok_chunks += 1
            rows.append(
                {
                    "chunk_start_utc": start.isoformat(),
                    "chunk_end_utc": end.isoformat(),
                    "status": "ok",
                    "row_count": int(len(frame)),
                    "path": str(out_path),
                    "error_message": "",
                }
            )
        except Exception as exc:
            failed_chunks += 1
            rows.append(
                {
                    "chunk_start_utc": start.isoformat(),
                    "chunk_end_utc": end.isoformat(),
                    "status": "error",
                    "row_count": 0,
                    "path": str(out_path),
                    "error_message": str(exc),
                }
            )
    manifest = _write_manifest(root, rows)
    return {
        "cache_dir": str(root),
        "chunk_count": len(rows),
        "ok_chunks": int(ok_chunks + skipped_chunks),
        "fetched_chunks": int(ok_chunks),
        "skipped_chunks": int(skipped_chunks),
        "failed_chunks": int(failed_chunks),
        "manifest_path": str(root / "cache_manifest.csv"),
        "manifest_rows": int(len(manifest)),
    }


def normalize_load_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "source"])
    out = frame.copy()
    out["datetime_utc"] = pd.to_datetime(out["datetime_utc"], utc=True, errors="coerce")
    out["load_kw"] = pd.to_numeric(out["load_kw"], errors="coerce")
    out["source"] = out.get("source", pd.Series(["influx"] * len(out))).fillna("influx")
    return (
        out[["datetime_utc", "load_kw", "source"]]
        .dropna(subset=["datetime_utc", "load_kw"])
        .sort_values("datetime_utc")
        .drop_duplicates("datetime_utc", keep="last")
        .reset_index(drop=True)
    )


def _chunk_file_sort_key(path: Path) -> str:
    match = re.search(r"load_(\d{8}T\d{6}Z)_", path.name)
    return match.group(1) if match else path.name


def load_cached_influx_history(
    cache_dir: str | Path = DEFAULT_CACHE_DIR,
    *,
    start_utc: Any | None = None,
    end_utc: Any | None = None,
) -> pd.DataFrame:
    root = Path(cache_dir)
    files = sorted(root.glob("load_*_*.csv"), key=_chunk_file_sort_key)
    frames: list[pd.DataFrame] = []
    for path in files:
        try:
            frame = normalize_load_frame(pd.read_csv(path))
            if not frame.empty:
                frames.append(frame)
        except Exception:
            continue
    if not frames:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "source"])
    out = pd.concat(frames, ignore_index=True, sort=False)
    out = normalize_load_frame(out)
    if start_utc is not None:
        out = out[out["datetime_utc"] >= _utc_ts(start_utc)]
    if end_utc is not None:
        out = out[out["datetime_utc"] <= _utc_ts(end_utc)]
    return out.reset_index(drop=True)
