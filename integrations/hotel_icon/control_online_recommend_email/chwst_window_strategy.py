from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import math
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo


HK_TZ = ZoneInfo("Asia/Hong_Kong")
CHWST_CANDIDATES_C = (8.5, 8.0, 7.5, 7.0)


@dataclass(frozen=True)
class ChwstWindow:
    window_id: str
    start_ts: int
    end_ts: int
    label: str


@dataclass(frozen=True)
class ChwstSelection:
    target_c: float
    forecast_p90_kw: float
    effective_capacity_kw: float
    capacity_utilization: float
    current_delta_t_c: float
    load_ratio: float
    estimated_chwr_c: float
    reason: str
    candidates: list[dict]


def active_chwst_window(ts: int) -> ChwstWindow:
    local = datetime.fromtimestamp(int(ts), tz=HK_TZ)
    day = local.date()
    if time(8, 0) <= local.time() < time(11, 0):
        start = datetime.combine(day, time(8, 0), tzinfo=HK_TZ)
        end = datetime.combine(day, time(11, 0), tzinfo=HK_TZ)
        label = "08:00-11:00"
    elif time(11, 0) <= local.time() < time(15, 0):
        start = datetime.combine(day, time(11, 0), tzinfo=HK_TZ)
        end = datetime.combine(day, time(15, 0), tzinfo=HK_TZ)
        label = "11:00-15:00"
    elif time(15, 0) <= local.time() < time(21, 0):
        start = datetime.combine(day, time(15, 0), tzinfo=HK_TZ)
        end = datetime.combine(day, time(21, 0), tzinfo=HK_TZ)
        label = "15:00-21:00"
    elif local.time() >= time(21, 0):
        start = datetime.combine(day, time(21, 0), tzinfo=HK_TZ)
        end = datetime.combine(day + timedelta(days=1), time(8, 0), tzinfo=HK_TZ)
        label = "21:00-next-day 08:00"
    else:
        start = datetime.combine(day - timedelta(days=1), time(21, 0), tzinfo=HK_TZ)
        end = datetime.combine(day, time(8, 0), tzinfo=HK_TZ)
        label = "21:00-next-day 08:00"
    window_id = f"{start:%Y-%m-%dT%H:%M}_{end:%Y-%m-%dT%H:%M}"
    return ChwstWindow(
        window_id=window_id,
        start_ts=int(start.timestamp()),
        end_ts=int(end.timestamp()),
        label=label,
    )


def _parse_utc_timestamp(value: object) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def _percentile(values: Sequence[float], percentile: float) -> float:
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * float(percentile) / 100.0
    lower = int(math.floor(rank))
    upper = int(math.ceil(rank))
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def forecast_p90_for_window(
    times_utc: Iterable[object],
    loads_kw: Iterable[object],
    window: ChwstWindow,
) -> tuple[float | None, int]:
    values: list[float] = []
    for raw_time, raw_load in zip(times_utc, loads_kw):
        point_ts = _parse_utc_timestamp(raw_time)
        try:
            load_kw = float(raw_load)
        except (TypeError, ValueError):
            continue
        if (
            point_ts is not None
            and math.isfinite(load_kw)
            and window.start_ts <= point_ts < window.end_ts
        ):
            values.append(load_kw)
    if not values:
        return None, 0
    return float(_percentile(values, 90.0)), len(values)


def select_window_chwst(
    current_chws_c: float,
    current_chwr_c: float,
    current_load_kw: float,
    forecast_p90_kw: float,
    effective_capacity_kw: float,
    chwr_rising: bool,
    estimated_chwr_limit_c: float = 13.5,
) -> ChwstSelection:
    current_load_kw = float(current_load_kw)
    forecast_p90_kw = float(forecast_p90_kw)
    effective_capacity_kw = float(effective_capacity_kw)
    if current_load_kw <= 0 or effective_capacity_kw <= 0:
        raise ValueError("current load and effective capacity must be positive")

    utilization = forecast_p90_kw / effective_capacity_kw
    delta_t = max(0.0, float(current_chwr_c) - float(current_chws_c))
    load_ratio = max(1.0, forecast_p90_kw / current_load_kw)
    audit: list[dict] = []

    for candidate_c in CHWST_CANDIDATES_C:
        estimated_chwr_c = candidate_c + delta_t * load_ratio
        rejection = None
        if utilization > 1.0:
            rejection = "capacity_overload"
        elif chwr_rising and candidate_c > float(current_chws_c):
            rejection = "chwr_rising"
        elif estimated_chwr_c >= float(estimated_chwr_limit_c):
            rejection = "estimated_chwr_limit"

        if rejection is None:
            return ChwstSelection(
                target_c=candidate_c,
                forecast_p90_kw=forecast_p90_kw,
                effective_capacity_kw=effective_capacity_kw,
                capacity_utilization=utilization,
                current_delta_t_c=delta_t,
                load_ratio=load_ratio,
                estimated_chwr_c=estimated_chwr_c,
                reason="highest_safe_candidate",
                candidates=audit,
            )
        audit.append(
            {
                "candidate_c": candidate_c,
                "estimated_chwr_c": estimated_chwr_c,
                "reason": rejection,
            }
        )

    fallback_estimated_chwr_c = 7.0 + delta_t * load_ratio
    return ChwstSelection(
        target_c=7.0,
        forecast_p90_kw=forecast_p90_kw,
        effective_capacity_kw=effective_capacity_kw,
        capacity_utilization=utilization,
        current_delta_t_c=delta_t,
        load_ratio=load_ratio,
        estimated_chwr_c=fallback_estimated_chwr_c,
        reason="safety_fallback_minimum",
        candidates=audit,
    )
