from __future__ import annotations

import math
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

from .types import CapacityShadowConfig, PreparedCapacitySamples


HK_TZ = ZoneInfo("Asia/Hong_Kong")
INTERVAL = pd.Timedelta(minutes=15)
EXPECTED_INTERVALS_PER_DAY = 96

# Stable audit category IDs mandated by the data contract. Their names retain
# the original default thresholds and intentionally do not change when a test
# or future caller configures a different numeric threshold.
DAILY_COMPLETENESS_REASON = "daily_completeness_below_70"
GROUP_INTERVALS_REASON = "group_intervals_below_8"

# Inclusive physical ranges used by the dataset eligibility gate.
COOLING_LOAD_RANGE_KW = (0.0, 20000.0)
CHILLED_WATER_SUPPLY_RANGE_C = (3.0, 15.0)
CHILLED_WATER_RETURN_RANGE_C = (5.0, 30.0)
CONDENSER_WATER_ENTERING_RANGE_C = (5.0, 40.0)
OUTDOOR_WET_BULB_RANGE_C = (-5.0, 40.0)
CHILLED_WATER_DELTA_T_RANGE_C = (1.0, 15.0)

UNIT_NAMES = ("WCC1", "WCC2", "WCC3", "WCC4")
STATUS_COLUMNS = tuple(f"{unit}_on" for unit in UNIT_NAMES)
FAULT_COLUMNS = tuple(f"{unit}_fault" for unit in UNIT_NAMES)
AVAILABILITY_COLUMNS = tuple(f"{unit}_available" for unit in UNIT_NAMES)
TEMPERATURE_COLUMNS = ("chwst_c", "chwr_c", "cwet_c", "outdoor_wet_bulb_c")
CORE_COLUMNS = (
    "load_kw",
    *STATUS_COLUMNS,
    *FAULT_COLUMNS,
    *AVAILABILITY_COLUMNS,
    *TEMPERATURE_COLUMNS,
    "water_temperature_control_ok",
)
AUDIT_SCHEMA_COLUMNS = (
    "datetime_utc",
    "datetime_hkt",
    "date_hkt",
    "load_kw",
    *STATUS_COLUMNS,
    *FAULT_COLUMNS,
    *AVAILABILITY_COLUMNS,
    *TEMPERATURE_COLUMNS,
    "water_temperature_control_ok",
    "large_count",
    "small_count",
    "derived_large_count",
    "derived_small_count",
    "chw_delta_t_c",
    "daily_core_valid_intervals",
    "daily_safe_intervals",
    "daily_completeness",
    "valid_group_intervals",
    "high_load_cutoff_kw",
    "accepted",
    "exclusion_reason",
)


def _parse_datetimes(frame: pd.DataFrame) -> pd.Series:
    if "datetime_utc" in frame.columns:
        return pd.to_datetime(frame["datetime_utc"], utc=True, errors="coerce")
    if "datetime_hkt" not in frame.columns:
        raise ValueError("frame must contain datetime_utc or datetime_hkt")
    parsed = pd.to_datetime(frame["datetime_hkt"], errors="coerce")
    if parsed.dt.tz is None:
        parsed = parsed.dt.tz_localize(HK_TZ, ambiguous="NaT", nonexistent="NaT")
    return parsed.dt.tz_convert("UTC")


def _aggregate_to_intervals(frame: pd.DataFrame) -> pd.DataFrame:
    work = frame.copy(deep=True)
    if work.empty and "datetime_utc" not in work.columns and "datetime_hkt" not in work.columns:
        return pd.DataFrame(
            {"datetime_utc": pd.Series([], dtype="datetime64[ns, UTC]")}
        )
    work["datetime_utc"] = _parse_datetimes(work)
    work = work.dropna(subset=["datetime_utc"])
    work["datetime_utc"] = work["datetime_utc"].dt.floor("15min")
    if work.empty:
        return work.reset_index(drop=True)

    aggregations: dict[str, str] = {}
    for column in work.columns:
        if column == "datetime_utc":
            continue
        aggregations[column] = "mean" if pd.api.types.is_numeric_dtype(work[column]) else "first"
    normalized = (
        work.groupby("datetime_utc", as_index=False, sort=True)
        .agg(aggregations)
        .reset_index(drop=True)
    )
    return normalized


def _effective_date(normalized: pd.DataFrame, requested: date | None) -> date | None:
    if requested is not None:
        return requested
    if normalized.empty:
        return None
    latest_hkt = normalized["datetime_utc"].dt.tz_convert(HK_TZ).max()
    return latest_hkt.date()


def _window_frame(
    normalized: pd.DataFrame,
    config: CapacityShadowConfig,
    effective_date_hkt: date | None,
) -> pd.DataFrame:
    if effective_date_hkt is None:
        return normalized.copy()
    end_hkt = pd.Timestamp(datetime.combine(effective_date_hkt, time.min, tzinfo=HK_TZ))
    start_hkt = end_hkt - pd.Timedelta(days=config.training_window_days)
    expected_utc = pd.date_range(
        start=start_hkt.tz_convert("UTC"),
        end=end_hkt.tz_convert("UTC"),
        freq="15min",
        inclusive="left",
    )
    if normalized.empty:
        return pd.DataFrame({"datetime_utc": expected_utc})
    timestamps_hkt = normalized["datetime_utc"].dt.tz_convert(HK_TZ)
    in_window = normalized.loc[(timestamps_hkt >= start_hkt) & (timestamps_hkt < end_hkt)].copy()
    return (
        in_window.set_index("datetime_utc")
        .reindex(expected_utc)
        .rename_axis("datetime_utc")
        .reset_index()
    )


def _in_inclusive_range(values: pd.Series, bounds: tuple[float, float]) -> pd.Series:
    return values.between(bounds[0], bounds[1], inclusive="both")


def _valid_binary(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.Series:
    return frame.loc[:, columns].isin((0, 1)).all(axis=1)


def _transition_mask(frame: pd.DataFrame, guard_minutes: int) -> pd.Series:
    mask = pd.Series(False, index=frame.index)
    if frame.empty:
        return mask
    known = _valid_binary(frame, STATUS_COLUMNS)
    known_rows = frame.loc[known, ["datetime_utc", *STATUS_COLUMNS]]
    if known_rows.empty:
        return mask
    combination = known_rows.loc[:, STATUS_COLUMNS].astype(int).astype(str).agg("|".join, axis=1)
    changes = combination.ne(combination.shift())
    if not changes.empty:
        changes.iloc[0] = False
    guard = pd.Timedelta(minutes=guard_minutes)
    for transition_time in known_rows.loc[changes, "datetime_utc"]:
        mask |= frame["datetime_utc"].between(
            transition_time - guard, transition_time + guard, inclusive="both"
        )
    return mask


def _empty_result(config: CapacityShadowConfig, expected_intervals: int) -> PreparedCapacitySamples:
    audit = pd.DataFrame(columns=AUDIT_SCHEMA_COLUMNS)
    reasons: list[str] = []
    if config.minimum_eligible_days > 0:
        reasons.append(f"eligible_days_below_{config.minimum_eligible_days}")
    if config.minimum_retained_intervals > 0:
        reasons.append(f"retained_intervals_below_{config.minimum_retained_intervals}")
    return PreparedCapacitySamples(
        accepted=audit.copy(),
        audit=audit,
        eligible_days=0,
        expected_intervals=expected_intervals,
        retained_intervals=0,
        training_eligible=False,
        blocking_reasons=tuple(reasons),
    )


def prepare_capacity_samples(
    frame: pd.DataFrame,
    config: CapacityShadowConfig,
    *,
    effective_date_hkt: date | None = None,
) -> PreparedCapacitySamples:
    """Return deterministic eligible high-load samples and one-reason-per-row audit.

    Input is copied, aligned to 15-minute UTC intervals, represented in HKT for
    calendar grouping, and restricted to complete HKT days preceding the
    effective date. This function performs no I/O and does not touch control
    state.
    """

    normalized = _aggregate_to_intervals(frame)
    effective = _effective_date(normalized, effective_date_hkt)
    work = _window_frame(normalized, config, effective).reset_index(drop=True)
    expected_intervals = len(work)
    if work.empty:
        return _empty_result(config, expected_intervals)

    for column in CORE_COLUMNS:
        if column not in work.columns:
            work[column] = pd.NA
    for column in CORE_COLUMNS + ("large_count", "small_count"):
        if column in work.columns:
            work[column] = pd.to_numeric(work[column], errors="coerce")

    work["datetime_hkt"] = work["datetime_utc"].dt.tz_convert(HK_TZ)
    work["date_hkt"] = work["datetime_hkt"].dt.date
    reason = pd.Series(pd.NA, index=work.index, dtype="object")

    missing_core = work.loc[:, CORE_COLUMNS].isna().any(axis=1)
    reason.loc[missing_core] = "missing_core_value"

    delta_t = work["chwr_c"] - work["chwst_c"]
    work["chw_delta_t_c"] = delta_t
    physical_valid = (
        _in_inclusive_range(work["load_kw"], COOLING_LOAD_RANGE_KW)
        & _in_inclusive_range(work["chwst_c"], CHILLED_WATER_SUPPLY_RANGE_C)
        & _in_inclusive_range(work["chwr_c"], CHILLED_WATER_RETURN_RANGE_C)
        & _in_inclusive_range(work["cwet_c"], CONDENSER_WATER_ENTERING_RANGE_C)
        & _in_inclusive_range(work["outdoor_wet_bulb_c"], OUTDOOR_WET_BULB_RANGE_C)
        & _in_inclusive_range(delta_t, CHILLED_WATER_DELTA_T_RANGE_C)
        & work["water_temperature_control_ok"].eq(1)
    )
    reason.loc[reason.isna() & ~physical_valid] = "invalid_temperature"

    fault_or_unavailable = (
        work.loc[:, FAULT_COLUMNS].ne(0).any(axis=1)
        | work.loc[:, AVAILABILITY_COLUMNS].ne(1).any(axis=1)
    )
    reason.loc[reason.isna() & fault_or_unavailable] = "fault_or_unavailable"

    status_known = _valid_binary(work, STATUS_COLUMNS)
    work["derived_large_count"] = work.loc[:, STATUS_COLUMNS[:3]].sum(axis=1, min_count=3)
    work["derived_small_count"] = work[STATUS_COLUMNS[3]]
    supplied_large = work["large_count"].copy() if "large_count" in work.columns else None
    supplied_small = work["small_count"].copy() if "small_count" in work.columns else None
    count_mismatch = pd.Series(False, index=work.index)
    if supplied_large is not None:
        count_mismatch |= supplied_large.isna() | supplied_large.ne(work["derived_large_count"])
    if supplied_small is not None:
        count_mismatch |= supplied_small.isna() | supplied_small.ne(work["derived_small_count"])
    work["large_count"] = work["derived_large_count"]
    work["small_count"] = work["derived_small_count"]
    off_while_loaded = work["large_count"].add(work["small_count"]).eq(0) & work["load_kw"].gt(0)
    unknown_or_off = ~status_known | count_mismatch | off_while_loaded
    reason.loc[reason.isna() & unknown_or_off] = "unknown_or_off_combo"

    transition = _transition_mask(work, config.transition_guard_minutes)
    reason.loc[reason.isna() & transition] = "transition_guard"

    safe_pre_high_load = reason.isna()
    safe_by_day = safe_pre_high_load.groupby(work["date_hkt"]).transform("sum")
    minimum_safe_intervals = math.ceil(
        EXPECTED_INTERVALS_PER_DAY * config.minimum_daily_completeness
    )
    work["daily_core_valid_intervals"] = safe_by_day.astype(int)
    work["daily_safe_intervals"] = safe_by_day.astype(int)
    work["daily_completeness"] = safe_by_day / EXPECTED_INTERVALS_PER_DAY
    complete_day = safe_by_day.ge(minimum_safe_intervals)
    reason.loc[reason.isna() & ~complete_day] = DAILY_COMPLETENESS_REASON
    eligible_days = int(work.loc[complete_day, "date_hkt"].nunique())

    candidate = reason.isna()
    group_keys = [work["date_hkt"], work["large_count"], work["small_count"]]
    group_intervals = candidate.astype(int).groupby(group_keys, dropna=False).transform("sum")
    work["valid_group_intervals"] = group_intervals.astype(int)
    group_too_small = group_intervals.lt(config.minimum_group_intervals)
    reason.loc[reason.isna() & group_too_small] = GROUP_INTERVALS_REASON

    work["high_load_cutoff_kw"] = float("nan")
    for _, indexes in work.loc[reason.isna()].groupby(
        ["date_hkt", "large_count", "small_count"], sort=True
    ).groups.items():
        group = work.loc[indexes].sort_values(
            ["load_kw", "datetime_utc"], ascending=[False, True], kind="mergesort"
        )
        retain_count = max(1, math.ceil(len(group) * config.high_load_fraction))
        retained_indexes = group.index[:retain_count]
        cutoff = float(group.loc[retained_indexes, "load_kw"].min())
        work.loc[indexes, "high_load_cutoff_kw"] = cutoff
        excluded_indexes = group.index[retain_count:]
        reason.loc[excluded_indexes] = "below_high_load_region"
        reason.loc[retained_indexes] = "accepted"

    reason = reason.fillna(GROUP_INTERVALS_REASON)
    work["exclusion_reason"] = reason
    work["accepted"] = reason.eq("accepted")
    audit = work.sort_values("datetime_utc", kind="mergesort").reset_index(drop=True)
    accepted = audit.loc[audit["accepted"]].copy().reset_index(drop=True)
    retained_intervals = len(accepted)

    blocking_reasons: list[str] = []
    if eligible_days < config.minimum_eligible_days:
        blocking_reasons.append(f"eligible_days_below_{config.minimum_eligible_days}")
    if retained_intervals < config.minimum_retained_intervals:
        blocking_reasons.append(f"retained_intervals_below_{config.minimum_retained_intervals}")
    return PreparedCapacitySamples(
        accepted=accepted,
        audit=audit,
        eligible_days=eligible_days,
        expected_intervals=expected_intervals,
        retained_intervals=retained_intervals,
        training_eligible=not blocking_reasons,
        blocking_reasons=tuple(blocking_reasons),
    )
