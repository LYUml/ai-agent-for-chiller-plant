#!/usr/bin/env python3
"""Run the Hotel ICON capacity estimator in daily shadow-only mode."""

from __future__ import annotations

import argparse
from importlib import import_module
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from control_online_recommend_email.capacity_shadow.data_source import (
        build_reference_conditions,
        load_capacity_training_frame,
        training_window_for_effective_date,
    )
    from control_online_recommend_email.capacity_shadow.job import run_daily_capacity_job
    from control_online_recommend_email.capacity_shadow.store import CapacityShadowStore
    from control_online_recommend_email.capacity_shadow.types import (
        BlockingReference,
        CapacityReferenceConditions,
        QueryWindow,
    )
except ModuleNotFoundError:  # Direct/Spyder execution from this package directory.
    from capacity_shadow.data_source import (  # type: ignore
        build_reference_conditions,
        load_capacity_training_frame,
        training_window_for_effective_date,
    )
    from capacity_shadow.job import run_daily_capacity_job  # type: ignore
    from capacity_shadow.store import CapacityShadowStore  # type: ignore
    from capacity_shadow.types import (  # type: ignore
        BlockingReference,
        CapacityReferenceConditions,
        QueryWindow,
    )


HKT = ZoneInfo("Asia/Hong_Kong")
PROJECT_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_RUNTIME_DIR = PACKAGE_DIR / "runtime" / "capacity_shadow"
DEFAULT_FIELD_LOG = PROJECT_DIR / "control_effect_analysis" / "control_period_log.xlsx"
DEFAULT_ONLINE_CONFIG = PACKAGE_DIR / "runtime" / "online_config.json"
HKO_METEOSTAT_STATION = "45005"
DEFAULT_INFLUX_URL = ""
DEFAULT_INFLUX_ORG = ""
DEFAULT_INFLUX_BUCKET = "hotelicon_TEST"
DEFAULT_INFLUX_MEASUREMENT = "bacnet_points"
DEFAULT_INFLUX_POINT_SOURCE = "field"
DEFAULT_INFLUX_OBJECT_TAG = "object_name"
DEFAULT_INFLUX_VALUE_FIELD = "present_value"


def _run_online_module() -> Any:
    try:
        return import_module("control_online_recommend_email.run_online")
    except ModuleNotFoundError as error:
        if error.name not in {"control_online_recommend_email", "control_online_recommend_email.run_online"}:
            raise
        return import_module("run_online")


@dataclass(frozen=True)
class RuntimeDependencies:
    training_loader: Callable[[date], pd.DataFrame]
    reference_loader: Callable[
        [date, pd.DataFrame], CapacityReferenceConditions | BlockingReference
    ]
    close: Callable[[], None] | None = None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Calculate one fail-closed Hotel ICON daily capacity shadow record."
    )
    parser.add_argument("--effective-date", help="HKT effective date (YYYY-MM-DD); defaults to today")
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME_DIR))
    parser.add_argument("--dry-run", action="store_true", help="Use a temporary store; do not write runtime-dir")
    parser.add_argument("--field-log", default=str(DEFAULT_FIELD_LOG))
    parser.add_argument("--online-config", default=str(DEFAULT_ONLINE_CONFIG))
    parser.add_argument("--url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_INFLUX_BUCKET))
    parser.add_argument("--token", default=os.getenv("HOTELICON_INFLUX_TOKEN") or None)
    parser.add_argument(
        "--influx-timeout-s",
        type=_positive_int,
        default=_positive_int(os.getenv("HOTELICON_CAPACITY_INFLUX_TIMEOUT_S", "180")),
        help="Read timeout for the 60-day historical query (default: 180 seconds)",
    )
    parser.add_argument(
        "--measurement",
        default=os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_INFLUX_MEASUREMENT),
    )
    parser.add_argument(
        "--point-source",
        choices=("field", "tag"),
        default=os.getenv("HOTELICON_INFLUX_POINT_SOURCE", DEFAULT_INFLUX_POINT_SOURCE),
    )
    parser.add_argument("--object-tag", default=DEFAULT_INFLUX_OBJECT_TAG)
    parser.add_argument("--value-field", default=DEFAULT_INFLUX_VALUE_FIELD)
    return parser


def _positive_int(value: str | int) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return parsed


def load_meteostat_hko_45005(window: QueryWindow) -> pd.DataFrame:
    """Load fixed-station native hourly history without interpolation."""
    from meteostat import hourly

    raw = hourly(
        HKO_METEOSTAT_STATION,
        window.start_utc,
        window.end_utc,
        timezone="UTC",
    ).fetch()
    if raw is None or raw.empty:
        return pd.DataFrame(columns=["datetime_utc", "temp", "rhum", "weather_source", "weather_quality"])
    weather = raw.reset_index()
    timestamp_name = "time" if "time" in weather.columns else weather.columns[0]
    weather = weather.rename(columns={timestamp_name: "datetime_utc"})
    weather["datetime_utc"] = pd.to_datetime(weather["datetime_utc"], utc=True, errors="coerce")
    start = pd.Timestamp(window.start_utc)
    end = pd.Timestamp(window.end_utc)
    weather = weather.loc[weather["datetime_utc"].between(start, end, inclusive="left")].copy()
    weather["weather_source"] = f"meteostat_{HKO_METEOSTAT_STATION}_native_hourly"
    weather["weather_quality"] = "good"
    return weather


def load_hko_forecast_for_effective_date(effective_date_hkt: date) -> pd.DataFrame:
    """Fetch HKO forecast data and retain only the exact effective HKT day."""
    online = _run_online_module()
    weather, _ = online.fetch_hko_ocf_weather(online.DEFAULT_HKO_OCF_URL)
    if weather is None or weather.empty or "datetime_utc" not in weather.columns:
        return pd.DataFrame()
    result = weather.copy(deep=True)
    timestamps = pd.to_datetime(result["datetime_utc"], utc=True, errors="coerce")
    result = result.loc[timestamps.dt.tz_convert(HKT).dt.date.eq(effective_date_hkt)].copy()
    result["weather_source"] = "hko_ocf_forecast"
    result["weather_quality"] = "good"
    return result


def _configured_field_points(payload: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("field_chws_sp_point_name", "field_chws_sp_point_names"):
        raw = payload.get(key)
        if not raw:
            continue
        items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
        values.extend(str(item).strip() for item in items if str(item).strip())
    return list(dict.fromkeys(values))


def build_runtime_dependencies(
    *,
    fetcher: Any,
    field_log_path: Path,
    online_config: dict[str, Any],
    historical_weather_loader: Callable[[QueryWindow], pd.DataFrame] = load_meteostat_hko_45005,
    forecast_weather_loader: Callable[[date], pd.DataFrame] = load_hko_forecast_for_effective_date,
    training_adapter: Callable[..., pd.DataFrame] = load_capacity_training_frame,
    measurement: str | None = None,
    point_source: str | None = None,
    object_tag: str | None = None,
    value_field: str | None = None,
) -> RuntimeDependencies:
    field_points = _configured_field_points(online_config)

    def training_loader(effective_date_hkt: date) -> pd.DataFrame:
        window = training_window_for_effective_date(effective_date_hkt, days=60)
        return training_adapter(
            fetcher,
            window,
            field_log_path,
            measurement=measurement,
            point_source=point_source,
            object_tag=object_tag,
            value_field=value_field,
            field_chws_sp_points=field_points,
            historical_weather_loader=historical_weather_loader,
        )

    def reference_loader(
        effective_date_hkt: date, history: pd.DataFrame
    ) -> CapacityReferenceConditions | BlockingReference:
        weather = forecast_weather_loader(effective_date_hkt)
        return build_reference_conditions(weather, history, effective_date_hkt)

    close = getattr(fetcher, "close", None)
    return RuntimeDependencies(
        training_loader=training_loader,
        reference_loader=reference_loader,
        close=close if callable(close) else None,
    )


def _live_dependencies(args: argparse.Namespace) -> RuntimeDependencies:
    online = _run_online_module()
    token = args.token.strip() if isinstance(args.token, str) else ""
    if not token:
        raise RuntimeError(
            "HOTELICON_INFLUX_TOKEN or explicit --token is required; refusing unauthenticated run"
        )
    config_payload = online.load_online_config(args.online_config)
    fetcher = online.InfluxFetcher(
        base_url=args.url,
        token=token,
        bucket=args.bucket,
        org=args.org,
        timeout_s=args.influx_timeout_s,
    )
    try:
        return build_runtime_dependencies(
            fetcher=fetcher,
            field_log_path=Path(args.field_log),
            online_config=config_payload,
            measurement=args.measurement,
            point_source=args.point_source,
            object_tag=args.object_tag,
            value_field=args.value_field,
        )
    except BaseException:
        fetcher.close()
        raise


def _effective_job_time(args: argparse.Namespace, now_hkt: datetime | None) -> datetime:
    current = now_hkt or datetime.now(HKT)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now_hkt must be timezone-aware")
    current = current.astimezone(HKT)
    if not args.effective_date:
        return current
    effective = date.fromisoformat(args.effective_date)
    return datetime.combine(effective, current.timetz().replace(tzinfo=HKT))


def run_from_args(
    args: argparse.Namespace,
    *,
    dependencies: RuntimeDependencies | None = None,
    now_hkt: datetime | None = None,
) -> int:
    deps = dependencies
    temporary: tempfile.TemporaryDirectory[str] | None = None
    try:
        job_time = _effective_job_time(args, now_hkt)
        if deps is None:
            deps = _live_dependencies(args)
        if args.dry_run:
            temporary = tempfile.TemporaryDirectory(prefix="hotel-icon-capacity-shadow-")
            store_root = Path(temporary.name)
        else:
            store_root = Path(args.runtime_dir).expanduser()
        store = CapacityShadowStore(
            store_root,
            today_hkt_provider=lambda: job_time.date(),
            now_hkt_provider=lambda: job_time,
        )
        outcome = run_daily_capacity_job(
            job_time,
            store,
            deps.training_loader,
            deps.reference_loader,
        )
        record = store.load_latest_valid()
        summary: dict[str, Any] = {
            "dry_run": bool(args.dry_run),
            "effective_date_hkt": job_time.date().isoformat(),
            "queried": outcome.queried,
            "status": outcome.status,
            "record": asdict(record) if record is not None else None,
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    finally:
        if temporary is not None:
            temporary.cleanup()
        if deps is not None and deps.close is not None:
            deps.close()


def main(argv: list[str] | None = None) -> int:
    return run_from_args(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
