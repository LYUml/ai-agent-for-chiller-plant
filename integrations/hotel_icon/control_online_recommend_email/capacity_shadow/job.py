"""Daily orchestration for the read-only Hotel ICON capacity shadow model."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from .dataset import CORE_COLUMNS, prepare_capacity_samples
from .model import evaluate_daily_capacity, fit_capacity_model
from .store import CapacityShadowStore, resolve_daily_record
from .types import (
    BlockingReference,
    CapacityEstimate,
    CapacityReferenceConditions,
    CapacityShadowConfig,
    DailyJobOutcome,
)


HKT = ZoneInfo("Asia/Hong_Kong")
EXPECTED_INTERVALS_PER_DAY = 96


def _effective_now_hkt(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now_hkt must be a timezone-aware datetime")
    return value.astimezone(HKT)


def _previous_day_core_completeness(frame: pd.DataFrame, effective_date: date) -> float:
    """Return unique 15-minute core-telemetry completeness for the prior HKT day."""
    if not isinstance(frame, pd.DataFrame) or not set(CORE_COLUMNS).issubset(frame.columns):
        return 0.0
    if "datetime_utc" in frame.columns:
        timestamps = pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce")
    elif "datetime_hkt" in frame.columns:
        timestamps = pd.to_datetime(frame["datetime_hkt"], errors="coerce")
        if timestamps.dt.tz is None:
            timestamps = timestamps.dt.tz_localize(HKT, ambiguous="NaT", nonexistent="NaT")
        timestamps = timestamps.dt.tz_convert("UTC")
    else:
        return 0.0
    prior_date = effective_date - timedelta(days=1)
    expected_hkt = pd.date_range(
        start=datetime.combine(prior_date, time.min, tzinfo=HKT),
        periods=EXPECTED_INTERVALS_PER_DAY,
        freq="15min",
    )
    expected_utc = expected_hkt.tz_convert("UTC")
    core_valid = frame.loc[:, CORE_COLUMNS].notna().all(axis=1)
    valid_intervals = timestamps.loc[
        core_valid & timestamps.isin(expected_utc)
    ].dropna().nunique()
    return min(float(valid_intervals) / EXPECTED_INTERVALS_PER_DAY, 1.0)


def run_daily_capacity_job(
    now_hkt: datetime,
    store: CapacityShadowStore,
    load_training_frame: Callable[[date], pd.DataFrame],
    load_reference: Callable[
        [date, pd.DataFrame], CapacityReferenceConditions | BlockingReference
    ],
    config: CapacityShadowConfig = CapacityShadowConfig(),
) -> DailyJobOutcome:
    """Run one idempotent HKT-day shadow estimate and persist its audit evidence.

    This function only reads source data and writes capacity-shadow artifacts. It
    has no control, publish, or Influx write path.
    """
    calculated_at = _effective_now_hkt(now_hkt)
    effective_date = calculated_at.date()

    with store.daily_job_lock():
        return _run_daily_capacity_job_locked(
            calculated_at,
            effective_date,
            store,
            load_training_frame,
            load_reference,
            config,
        )


def _run_daily_capacity_job_locked(
    calculated_at: datetime,
    effective_date: date,
    store: CapacityShadowStore,
    load_training_frame: Callable[[date], pd.DataFrame],
    load_reference: Callable[
        [date, pd.DataFrame], CapacityReferenceConditions | BlockingReference
    ],
    config: CapacityShadowConfig,
) -> DailyJobOutcome:
    """Execute has/query/fit/bundle while the caller holds the daily job lock."""

    # This integrity-aware check must happen before any external query. Store
    # integrity failures deliberately propagate and therefore cannot be hidden by
    # a newly calculated replacement.
    if store.has_effective_date(effective_date):
        return DailyJobOutcome(status="already_recorded", queried=False)

    training = load_training_frame(effective_date)
    if not isinstance(training, pd.DataFrame):
        raise TypeError("load_training_frame must return a pandas DataFrame")

    # Validate persisted authority before replacing even the audit artifact.
    previous = store.load_latest_valid()
    prepared = prepare_capacity_samples(
        training,
        config,
        effective_date_hkt=effective_date,
    )
    completeness = _previous_day_core_completeness(training, effective_date)
    reference_source = "unavailable"

    if completeness < config.minimum_daily_completeness:
        estimate = CapacityEstimate.unavailable(("previous_day_incomplete",))
    elif not prepared.training_eligible:
        estimate = CapacityEstimate.unavailable(prepared.blocking_reasons)
    else:
        reference = load_reference(effective_date, training.copy(deep=True))
        if isinstance(reference, BlockingReference):
            estimate = CapacityEstimate.unavailable((reference.reason,))
        elif not isinstance(reference, CapacityReferenceConditions):
            raise TypeError(
                "load_reference must return CapacityReferenceConditions or BlockingReference"
            )
        else:
            reference_source = reference.weather_source
            model = fit_capacity_model(prepared, config)
            if model.blocking_reasons:
                estimate = CapacityEstimate.unavailable(model.blocking_reasons)
            else:
                estimate = evaluate_daily_capacity(model, reference, config)

    metadata = {
        "training_window_days": config.training_window_days,
        "eligible_days": prepared.eligible_days,
        "sample_count": prepared.retained_intervals,
        "weather_reference_source": reference_source,
        "previous_day_core_completeness": completeness,
    }
    record = resolve_daily_record(
        estimate,
        previous,
        effective_date,
        calculated_at_hkt=calculated_at,
        metadata=metadata,
        config=config,
    )
    committed = store.write_daily_bundle(record, prepared.audit)
    return DailyJobOutcome(status=committed.status, queried=True)


__all__ = ["run_daily_capacity_job"]

