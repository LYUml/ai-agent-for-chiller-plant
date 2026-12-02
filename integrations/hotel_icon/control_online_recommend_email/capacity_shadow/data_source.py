"""Read-only Hotel ICON history adapters for the capacity shadow model."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import theilslopes

from .types import BlockingReference, CapacityReferenceConditions, QueryWindow


HKT = ZoneInfo("Asia/Hong_Kong")
UTC = ZoneInfo("UTC")
MINIMUM_CWET_MAPPING_SAMPLES = 20
INFLUX_HISTORY_CHUNK_DAYS = 7
OUTPUT_COLUMNS = (
    "datetime_utc",
    "load_kw",
    "load_source",
    "direct_cooling_load_kw",
    "WCC1_on",
    "WCC2_on",
    "WCC3_on",
    "WCC4_on",
    "WCC1_fault",
    "WCC2_fault",
    "WCC3_fault",
    "WCC4_fault",
    "WCC1_available",
    "WCC2_available",
    "WCC3_available",
    "WCC4_available",
    "large_count",
    "small_count",
    "chwst_c",
    "chwr_c",
    "cwet_c",
    "outdoor_wet_bulb_c",
    "field_chws_sp_c",
    "field_chws_sp_source",
    "field_control_log_quality",
    "chwst_source",
    "cwet_source",
    "outdoor_wet_bulb_source",
    "weather_source",
    "weather_quality",
    "data_quality",
    "quality_ok",
    "quality_flags",
    "water_temperature_control_ok",
)


def _run_online_module() -> Any:
    try:
        return import_module("run_online")
    except ModuleNotFoundError as error:
        if error.name != "run_online":
            raise
        return import_module("control_online_recommend_email.run_online")


def _estimate_wet_bulb_c(temp: Any, rhum: Any) -> float | None:
    # Stull (2011), Eq. 1, https://doi.org/10.1175/JAMC-D-11-0143.1
    # Use only warm-weather, near-sea-level inputs for the Hotel ICON shadow model.
    from math import atan, sqrt
    try:
        t, rh = float(temp), float(rhum)
    except (TypeError, ValueError):
        return None
    if not (0 <= t <= 50 and 5 <= rh <= 99):
        return None
    return (t * atan(0.151977 * sqrt(rh + 8.313659)) + atan(t + rh)
            - atan(rh - 1.676331) + 0.00391838 * rh ** 1.5 * atan(0.023101 * rh)
            - 4.686035)


def training_window_for_effective_date(
    effective_date_hkt: date | str,
    days: int = 60,
) -> QueryWindow:
    """Return the completed HKT-day window ending at effective-day midnight."""
    if not isinstance(days, int) or isinstance(days, bool) or days <= 0:
        raise ValueError("days must be a positive integer")
    effective = pd.Timestamp(effective_date_hkt)
    if pd.isna(effective):
        raise ValueError("effective_date_hkt must be a valid date")
    if effective.tzinfo is not None:
        effective = effective.tz_convert(HKT).tz_localize(None)
    end_hkt = datetime.combine(effective.date(), time.min, tzinfo=HKT)
    start_hkt = end_hkt - timedelta(days=days)
    return QueryWindow(start_hkt.astimezone(UTC), end_hkt.astimezone(UTC))


def _credible_setpoint(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    return numeric.where(numeric.between(4.0, 15.0, inclusive="both"))


def _clock_minutes(value: Any) -> int | None:
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    if text == "24:00":
        return 24 * 60
    try:
        parts = text.split(":")
        return int(parts[0]) * 60 + int(parts[1])
    except (ValueError, IndexError):
        return None


def _explicit_true(value: Any) -> bool:
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return value is True or value == 1


def _field_log_values(
    index_utc: pd.Series, path: str | Path | None
) -> tuple[pd.Series, str]:
    result = pd.Series(np.nan, index=index_utc.index, dtype=float)
    if path is None or not Path(path).is_file():
        return result, "missing"
    try:
        log = pd.read_excel(path, engine="openpyxl")
    except Exception:
        return result, "unavailable"
    if log.empty or "date" not in log.columns:
        return result, "unavailable"
    timestamps_hkt = pd.to_datetime(index_utc, utc=True, errors="coerce").dt.tz_convert(HKT)
    for _, row in log.iterrows():
        try:
            base_date = pd.Timestamp(row.get("date")).date()
        except (TypeError, ValueError):
            continue
        start_minutes = _clock_minutes(row.get("start_time_hkt"))
        end_minutes = _clock_minutes(row.get("end_time_hkt"))
        value = pd.to_numeric(pd.Series([row.get("chwst_after_c")]), errors="coerce").iloc[0]
        if start_minutes is None or end_minutes is None or pd.isna(value):
            continue
        start = datetime.combine(base_date, time.min, tzinfo=HKT) + timedelta(minutes=start_minutes)
        crosses = _explicit_true(row.get("crosses_midnight")) or end_minutes <= start_minutes
        end_date = base_date + timedelta(days=1) if crosses else base_date
        end = datetime.combine(end_date, time.min, tzinfo=HKT) + timedelta(minutes=end_minutes)
        mask = (timestamps_hkt >= start) & (timestamps_hkt < end)
        result.loc[mask] = float(value)
    return _credible_setpoint(result), "good"


def _point_has_value(frame: pd.DataFrame, point: str) -> pd.Series:
    if point not in frame.columns:
        return pd.Series(False, index=frame.index)
    return frame[point].notna()


def _quality_flags(raw: pd.DataFrame, mapped: pd.DataFrame, online: Any) -> list[str]:
    flags: list[str] = []
    binary_groups = (
        (online.WCC_STATUS_POINTS, "status"),
        (online.WCC_CHWS_VALVE_POINTS, "valve"),
        (online.WCC_FAULT_POINTS, "fault"),
        (online.WCC_AUTO_POINTS, "auto"),
    )
    for chiller in online.WCC_STATUS_POINTS:
        status_point = online.WCC_STATUS_POINTS[chiller]
        valve_point = online.WCC_CHWS_VALVE_POINTS[chiller]
        for group, label in binary_groups:
            point = group[chiller]
            if _point_has_value(raw, point).iloc[0]:
                numeric = pd.to_numeric(pd.Series([raw.iloc[0][point]]), errors="coerce").iloc[0]
                if pd.isna(numeric) or float(numeric) not in (0.0, 1.0):
                    flags.append(f"{chiller}_{label}_invalid_binary")
        if _point_has_value(raw, status_point).iloc[0] and _point_has_value(raw, valve_point).iloc[0]:
            status = pd.to_numeric(pd.Series([raw.iloc[0][status_point]]), errors="coerce").iloc[0]
            valve = pd.to_numeric(pd.Series([raw.iloc[0][valve_point]]), errors="coerce").iloc[0]
            if status in (0, 1) and valve in (0, 1) and int(status) != int(valve):
                flags.append(f"{chiller}_status_valve_contradiction")
        on = int(mapped.iloc[0].get(f"{chiller}_on", 0) or 0)
        fault = int(mapped.iloc[0].get(f"{chiller}_fault", 1) or 0)
        available = int(mapped.iloc[0].get(f"{chiller}_available", 0) or 0)
        if on and fault:
            flags.append(f"{chiller}_on_with_fault")
        if on and not available:
            flags.append(f"{chiller}_on_while_unavailable")
    return flags


def _empty_training_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=list(OUTPUT_COLUMNS))


def _flatten_point_group(group: Any) -> set[str]:
    values = group.values() if isinstance(group, dict) else group
    names: set[str] = set()
    for value in values:
        if isinstance(value, str):
            names.add(value)
        else:
            names.update(item for item in value if isinstance(item, str))
    return names


def capacity_model_object_groups(
    field_chws_sp_points: Iterable[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Resolve continuous/discrete point groups from the proven online constants."""
    online = _run_online_module()
    continuous: set[str] = set(field_chws_sp_points)
    for group in (
        online.ZONE_FLOW_POINTS,
        online.ZONE_SUPPLY_TEMP_POINTS,
        online.ZONE_DELTA_T_POINTS,
        online.WCC_POWER_POINTS,
        online.TOWER_SUPPLY_POINTS,
        online.TOWER_RETURN_POINTS,
        online.SCHWP_DP_POINTS,
        online.TOTAL_KW_POINTS,
        online.CHW_RETURN_POINTS,
        online.CHW_SUPPLY_POINTS,
    ):
        continuous.update(_flatten_point_group(group))
    all_objects = set(online._decision_bacnet_objects()) | set(field_chws_sp_points)
    continuous &= all_objects
    discrete = all_objects - continuous
    return tuple(sorted(continuous)), tuple(sorted(discrete))


def __getattr__(name: str) -> Any:
    """Expose named point tuples lazily without importing the online runner eagerly."""
    if name not in {
        "CAPACITY_MODEL_CONTINUOUS_OBJECTS",
        "CAPACITY_MODEL_DISCRETE_OBJECTS",
    }:
        raise AttributeError(name)
    continuous, discrete = capacity_model_object_groups()
    globals()["CAPACITY_MODEL_CONTINUOUS_OBJECTS"] = continuous
    globals()["CAPACITY_MODEL_DISCRETE_OBJECTS"] = discrete
    return globals()[name]


def _merge_point_frames(
    continuous: pd.DataFrame,
    discrete: pd.DataFrame,
) -> pd.DataFrame:
    for label, frame in (("continuous", continuous), ("discrete", discrete)):
        if not isinstance(frame, pd.DataFrame) or "_time" not in frame.columns:
            raise RuntimeError(f"{label} Influx result must contain _time")
        if frame["_time"].duplicated().any():
            raise RuntimeError(f"{label} Influx result contains duplicate _time rows")
    overlap = (set(continuous.columns) & set(discrete.columns)) - {"_time"}
    if overlap:
        raise RuntimeError(f"continuous/discrete point groups overlap: {sorted(overlap)}")
    return (
        pd.merge(
            continuous,
            discrete,
            on="_time",
            how="outer",
            validate="one_to_one",
        )
        .sort_values("_time")
        .reset_index(drop=True)
    )


def _read_point_frame_in_chunks(
    fetcher: Any,
    window: QueryWindow,
    *,
    object_names: list[str],
    aggregate_fn: str,
    window_minutes: int,
    measurement: str,
    point_source: str,
    object_tag: str,
    value_field: str,
    chunk_days: int = INFLUX_HISTORY_CHUNK_DAYS,
) -> pd.DataFrame:
    """Read a long half-open window as bounded, contiguous Influx queries."""
    if chunk_days <= 0:
        raise ValueError("chunk_days must be positive")
    start = pd.Timestamp(window.start_utc)
    end = pd.Timestamp(window.end_utc)
    chunk = pd.Timedelta(days=chunk_days)
    frames: list[pd.DataFrame] = []
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + chunk, end)
        frame = fetcher.read_bacnet_points_between(
            start_utc=cursor,
            end_utc=chunk_end,
            window_minutes=window_minutes,
            measurement=measurement,
            object_names=object_names,
            point_source=point_source,
            object_tag=object_tag,
            value_field=value_field,
            aggregate_fn=aggregate_fn,
        )
        if not isinstance(frame, pd.DataFrame) or "_time" not in frame.columns:
            raise RuntimeError(f"{aggregate_fn} Influx chunk must contain _time")
        timestamps = pd.to_datetime(frame["_time"], utc=True, errors="coerce")
        if timestamps.isna().any():
            raise RuntimeError(f"{aggregate_fn} Influx chunk contains invalid _time")
        bounded = frame.loc[timestamps.ge(cursor) & timestamps.lt(chunk_end)].copy(deep=True)
        frames.append(bounded)
        cursor = chunk_end
    combined = pd.concat(frames, ignore_index=True, sort=False)
    if combined["_time"].duplicated().any():
        raise RuntimeError(f"{aggregate_fn} Influx chunks contain duplicate _time rows")
    return combined.sort_values("_time").reset_index(drop=True)


def _historical_weather_values(weather: pd.DataFrame) -> pd.DataFrame:
    if weather.empty or "datetime_utc" not in weather.columns:
        return pd.DataFrame(
            columns=["_weather_datetime_utc", "_weather_wet_bulb_c", "_weather_source", "_weather_quality"]
        )
    timestamps = pd.to_datetime(weather["datetime_utc"], utc=True, errors="coerce")
    wet_bulb = _numeric_column(
        weather, ("outdoor_wet_bulb_c", "wet_bulb_c", "wetbulb_c")
    )
    derived = wet_bulb.isna()
    if derived.any():
        temperature = _numeric_column(
            weather, ("temp", "temperature_c", "ForecastTemperature")
        )
        humidity = _numeric_column(
            weather, ("rhum", "relative_humidity_pct", "ForecastRelativeHumidity")
        )
        calculated = pd.Series(
            [_estimate_wet_bulb_c(temp, rhum) for temp, rhum in zip(temperature, humidity)],
            index=weather.index,
            dtype=float,
        )
        wet_bulb = wet_bulb.where(~derived, calculated)
    credible = wet_bulb.between(-10.0, 40.0, inclusive="both")
    if "weather_quality" in weather.columns:
        quality_text = weather["weather_quality"].astype(str).str.strip().str.lower()
        credible &= ~quality_text.isin(
            {"bad", "invalid", "missing", "unavailable", "failed", "false", "0"}
        )
        quality = weather["weather_quality"].astype(str)
    else:
        quality = pd.Series("good", index=weather.index, dtype=object)
    if "weather_source" in weather.columns:
        source = weather["weather_source"].fillna("historical_weather").astype(str)
    else:
        source = pd.Series(
            np.where(derived, "historical_weather_temp_rhum", "historical_weather_wet_bulb"),
            index=weather.index,
        )
    prepared = pd.DataFrame(
        {
            "_weather_datetime_utc": timestamps,
            "_weather_wet_bulb_c": wet_bulb,
            "_weather_source": source,
            "_weather_quality": quality,
        }
    )
    return (
        prepared.loc[credible & timestamps.notna()]
        .sort_values("_weather_datetime_utc")
        .drop_duplicates("_weather_datetime_utc", keep="last")
        .reset_index(drop=True)
    )


def _credible_quality_mask(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(True, index=frame.index, dtype=bool)
    text = frame[column].astype(str).str.strip().str.lower()
    return ~text.isin(
        {"bad", "invalid", "missing", "unavailable", "failed", "false", "0", "nan", "none"}
    )


def merge_historical_weather(
    training_df: pd.DataFrame,
    weather_df: pd.DataFrame,
    *,
    tolerance: str | pd.Timedelta = "90min",
) -> pd.DataFrame:
    """Merge credible weather to training rows without bridging gaps over 90 min."""
    training = training_df.copy(deep=True)
    weather = weather_df.copy(deep=True)
    tolerance_value = pd.Timedelta(tolerance)
    if tolerance_value <= pd.Timedelta(0) or tolerance_value > pd.Timedelta(minutes=90):
        raise ValueError("weather merge tolerance must be in (0, 90min]")
    if "datetime_utc" not in training.columns:
        raise ValueError("training_df must contain datetime_utc")
    training_time = pd.to_datetime(training["datetime_utc"], utc=True, errors="coerce")
    existing_wet = _numeric_column(
        training, ("outdoor_wet_bulb_c", "wet_bulb_c", "wetbulb_c")
    )
    existing_source = training.get(
        "weather_source",
        training.get(
            "outdoor_wet_bulb_source",
            pd.Series("missing", index=training.index, dtype=object),
        ),
    ).fillna("missing").astype(str)
    existing_quality = training.get(
        "weather_quality",
        pd.Series(np.where(existing_wet.notna(), "good", "missing"), index=training.index),
    ).fillna("missing").astype(str)
    existing_credible = (
        existing_wet.between(-10.0, 40.0, inclusive="both")
        & _credible_quality_mask(
            pd.DataFrame({"weather_quality": existing_quality}), "weather_quality"
        )
    )
    existing_wet = existing_wet.where(existing_credible)
    existing_source = existing_source.where(existing_credible, "missing")
    existing_quality = existing_quality.where(existing_credible, "missing")

    prepared_weather = _historical_weather_values(weather)
    matched_wet = pd.Series(np.nan, index=training.index, dtype=float)
    matched_source = pd.Series("missing", index=training.index, dtype=object)
    matched_quality = pd.Series("missing", index=training.index, dtype=object)
    valid_training = training_time.notna()
    if valid_training.any() and not prepared_weather.empty:
        left = pd.DataFrame(
            {
                "_row": training.index[valid_training],
                "_training_datetime_utc": training_time.loc[valid_training],
            }
        ).sort_values("_training_datetime_utc")
        left["_training_datetime_utc"] = left["_training_datetime_utc"].dt.as_unit("ns")
        prepared_weather["_weather_datetime_utc"] = prepared_weather["_weather_datetime_utc"].dt.as_unit("ns")
        merged = pd.merge_asof(
            left,
            prepared_weather,
            left_on="_training_datetime_utc",
            right_on="_weather_datetime_utc",
            direction="backward",
            tolerance=tolerance_value,
        ).set_index("_row")
        matched_wet.loc[merged.index] = merged["_weather_wet_bulb_c"]
        matched_source.loc[merged.index] = merged["_weather_source"].fillna("missing")
        matched_quality.loc[merged.index] = merged["_weather_quality"].fillna("missing")

    use_weather = existing_wet.isna() & matched_wet.notna()
    training["outdoor_wet_bulb_c"] = existing_wet.where(~use_weather, matched_wet)
    training["weather_source"] = existing_source.where(~use_weather, matched_source)
    training["weather_quality"] = existing_quality.where(~use_weather, matched_quality)
    training.loc[training["outdoor_wet_bulb_c"].isna(), ["weather_source", "weather_quality"]] = [
        "missing",
        "missing",
    ]
    training["outdoor_wet_bulb_source"] = training["weather_source"]
    return training


def load_capacity_training_frame(
    fetcher: Any,
    window: QueryWindow,
    field_log_path: str | Path | None,
    *,
    window_minutes: int = 15,
    measurement: str | None = None,
    point_source: str | None = None,
    object_tag: str | None = None,
    value_field: str | None = None,
    field_chws_sp_points: Iterable[str] | None = None,
    historical_weather_frame: pd.DataFrame | None = None,
    historical_weather_loader: Callable[[QueryWindow], pd.DataFrame] | None = None,
) -> pd.DataFrame:
    """Load and audit capacity-training inputs without performing any writes."""
    if not isinstance(window, QueryWindow):
        raise TypeError("window must be a QueryWindow")
    if historical_weather_frame is not None and historical_weather_loader is not None:
        raise ValueError("provide historical_weather_frame or historical_weather_loader, not both")
    online = _run_online_module()
    measurement = online.DEFAULT_MEASUREMENT if measurement is None else measurement
    point_source = online.DEFAULT_POINT_SOURCE if point_source is None else point_source
    object_tag = online.DEFAULT_OBJECT_TAG if object_tag is None else object_tag
    value_field = online.DEFAULT_VALUE_FIELD if value_field is None else value_field
    setpoint_points = list(
        online.FIELD_CHWS_SP_POINTS if field_chws_sp_points is None else field_chws_sp_points
    )
    continuous_objects, discrete_objects = capacity_model_object_groups(setpoint_points)
    continuous_raw = _read_point_frame_in_chunks(
        fetcher,
        window,
        object_names=list(continuous_objects),
        aggregate_fn="mean",
        window_minutes=window_minutes,
        measurement=measurement,
        point_source=point_source,
        object_tag=object_tag,
        value_field=value_field,
    )
    discrete_raw = _read_point_frame_in_chunks(
        fetcher,
        window,
        object_names=list(discrete_objects),
        aggregate_fn="last",
        window_minutes=window_minutes,
        measurement=measurement,
        point_source=point_source,
        object_tag=object_tag,
        value_field=value_field,
    )
    raw_input = _merge_point_frames(continuous_raw, discrete_raw)
    if raw_input is None or not isinstance(raw_input, pd.DataFrame) or raw_input.empty:
        return _empty_training_frame()
    raw = online.normalize_history(raw_input.copy(deep=True))
    mapped = online.bacnet_history_to_controller_df_with_config(raw, setpoint_points)
    if mapped.empty:
        return _empty_training_frame()

    output = mapped.copy(deep=True)
    output["datetime_utc"] = pd.to_datetime(output["datetime_utc"], utc=True, errors="coerce")
    output["measured_chw_supply_c"] = pd.to_numeric(output.get("chws_c"), errors="coerce")
    measured_setpoint = _credible_setpoint(output.get("field_chws_sp_c", pd.Series(np.nan, index=output.index)))
    log_setpoint, field_log_quality = _field_log_values(
        output["datetime_utc"], field_log_path
    )
    field_setpoint = measured_setpoint.combine_first(log_setpoint)
    output["field_chws_sp_c"] = field_setpoint
    output["field_chws_sp_source"] = np.select(
        [measured_setpoint.notna(), measured_setpoint.isna() & log_setpoint.notna()],
        ["measured_trend", "field_control_period_log"],
        default=(
            "field_control_period_log_unavailable"
            if field_log_quality == "unavailable"
            else "not_recorded"
        ),
    )
    output["field_control_log_quality"] = field_log_quality
    output["chwst_c"] = field_setpoint.combine_first(output["measured_chw_supply_c"])
    output["chwst_source"] = np.where(
        field_setpoint.notna(), output["field_chws_sp_source"], "measured_chw_supply_temperature"
    )
    output["cwet_c"] = pd.to_numeric(output.get("cws_supply_c"), errors="coerce")
    output["cwet_source"] = np.where(output["cwet_c"].notna(), "measured_tower_supply", "missing")

    if "outdoor_wet_bulb_c" in raw.columns:
        wet_bulb = pd.to_numeric(raw["outdoor_wet_bulb_c"], errors="coerce")
        wet_source = "measured_trend"
    elif {"temp", "rhum"}.issubset(raw.columns):
        wet_bulb = pd.Series(
            [_estimate_wet_bulb_c(temp, rhum) for temp, rhum in zip(raw["temp"], raw["rhum"])],
            index=raw.index,
            dtype=float,
        )
        wet_source = "calculated_from_temperature_rh"
    else:
        wet_bulb = pd.Series(np.nan, index=output.index, dtype=float)
        wet_source = "missing"
    output["outdoor_wet_bulb_c"] = wet_bulb.to_numpy()
    output["outdoor_wet_bulb_source"] = np.where(wet_bulb.notna(), wet_source, "missing")
    output["weather_source"] = output["outdoor_wet_bulb_source"]
    output["weather_quality"] = np.where(wet_bulb.notna(), "good", "missing")
    if historical_weather_loader is not None:
        historical_weather_frame = historical_weather_loader(window)
    output = merge_historical_weather(
        output,
        historical_weather_frame if historical_weather_frame is not None else pd.DataFrame(),
    )

    for chiller in online.WCC_STATUS_POINTS:
        output[f"{chiller}_on"] = pd.to_numeric(output[f"{chiller}_on"], errors="coerce").fillna(0).astype(int)
        output[f"{chiller}_fault"] = pd.to_numeric(output[f"{chiller}_fault"], errors="coerce").fillna(1).astype(int)
        output[f"{chiller}_available"] = pd.to_numeric(output[f"{chiller}_available"], errors="coerce").fillna(0).astype(int)
    output["large_count"] = output[[f"WCC{i}_on" for i in (1, 2, 3)]].sum(axis=1).astype(int)
    output["small_count"] = output["WCC4_on"].astype(int)

    all_flags: list[str] = []
    qualities: list[str] = []
    for position in range(len(output)):
        flags = _quality_flags(raw.iloc[[position]], output.iloc[[position]], online)
        all_flags.append(";".join(flags) if flags else "ok")
        qualities.append("bad" if flags else "good")
    output["quality_flags"] = all_flags
    output["data_quality"] = qualities
    output["quality_ok"] = output["data_quality"].eq("good")
    output["water_temperature_control_ok"] = (
        output["chwst_c"].between(4.0, 15.0, inclusive="both")
        & pd.to_numeric(output["chwr_c"], errors="coerce").between(4.0, 25.0, inclusive="both")
        & output["cwet_c"].between(10.0, 45.0, inclusive="both")
        & output["quality_ok"]
        & ~(
            output["field_control_log_quality"].eq("unavailable")
            & measured_setpoint.isna()
        )
    )
    return output.reset_index(drop=True)


def _numeric_column(frame: pd.DataFrame, candidates: Iterable[str]) -> pd.Series:
    for name in candidates:
        if name in frame.columns:
            return pd.to_numeric(frame[name], errors="coerce")
    return pd.Series(np.nan, index=frame.index, dtype=float)


def build_reference_conditions(
    weather_frame: pd.DataFrame,
    history: pd.DataFrame,
    effective_date_hkt: date | str,
) -> CapacityReferenceConditions | BlockingReference:
    """Build a fail-closed 7 C reference at the forecast maximum wet bulb."""
    weather = weather_frame.copy(deep=True)
    historical = history.copy(deep=True)
    effective_date = pd.Timestamp(effective_date_hkt).date()
    if "datetime_utc" in weather.columns:
        weather_dates = (
            pd.to_datetime(weather["datetime_utc"], utc=True, errors="coerce")
            .dt.tz_convert(HKT)
            .dt.date
        )
    elif "datetime_hkt" in weather.columns:
        weather_time = pd.to_datetime(weather["datetime_hkt"], errors="coerce")
        if weather_time.dt.tz is None:
            weather_time = weather_time.dt.tz_localize(HKT, ambiguous="NaT", nonexistent="NaT")
        else:
            weather_time = weather_time.dt.tz_convert(HKT)
        weather_dates = weather_time.dt.date
    else:
        date_column = next(
            (name for name in ("date_hkt", "forecast_date_hkt", "date") if name in weather.columns),
            None,
        )
        weather_dates = (
            pd.to_datetime(weather[date_column], errors="coerce").dt.date
            if date_column is not None
            else pd.Series(pd.NaT, index=weather.index)
        )
    weather = weather.loc[weather_dates.eq(effective_date)].copy()
    weather = weather.loc[_credible_quality_mask(weather, "weather_quality")].copy()
    if weather.empty:
        return BlockingReference("missing_effective_day_weather")
    wet = _numeric_column(weather, ("outdoor_wet_bulb_c", "wet_bulb_c", "wetbulb_c"))
    if wet.isna().all():
        temperature = _numeric_column(weather, ("temp", "temperature_c", "ForecastTemperature"))
        humidity = _numeric_column(weather, ("rhum", "relative_humidity_pct", "ForecastRelativeHumidity"))
        wet = pd.Series(
            [_estimate_wet_bulb_c(temp, rhum) for temp, rhum in zip(temperature, humidity)],
            index=weather.index,
            dtype=float,
        )
    credible_wet = wet.where(wet.between(-10.0, 40.0, inclusive="both")).dropna()
    if credible_wet.empty:
        return BlockingReference("missing_credible_weather_wet_bulb")
    target_wet_bulb = float(credible_wet.max())
    peak_index = credible_wet.idxmax()

    forecast_cwet = _numeric_column(weather, ("cwet_c", "forecast_cwet_c"))
    if peak_index in forecast_cwet.index:
        cwet_at_peak = forecast_cwet.loc[peak_index]
        cwet_quality_ok = bool(_credible_quality_mask(weather, "cwet_quality").loc[peak_index])
        if cwet_quality_ok and pd.notna(cwet_at_peak) and 10.0 <= float(cwet_at_peak) <= 45.0:
            return CapacityReferenceConditions(
                chwst_c=7.0,
                cwet_c=float(cwet_at_peak),
                outdoor_wet_bulb_c=target_wet_bulb,
                weather_source="forecast_wet_bulb_and_cwet",
            )

    history_wet = _numeric_column(
        historical, ("outdoor_wet_bulb_c", "wet_bulb_c", "wetbulb_c")
    )
    history_cwet = _numeric_column(historical, ("cwet_c", "cws_supply_c"))
    pairs = pd.DataFrame({"wet": history_wet, "cwet": history_cwet}).dropna()
    pairs = pairs[
        pairs["wet"].between(-10.0, 40.0, inclusive="both")
        & pairs["cwet"].between(10.0, 45.0, inclusive="both")
    ]
    if len(pairs) < MINIMUM_CWET_MAPPING_SAMPLES:
        return BlockingReference("insufficient_historical_cwet_mapping_samples")
    if not float(pairs["wet"].min()) <= target_wet_bulb <= float(pairs["wet"].max()):
        return BlockingReference("forecast_wet_bulb_outside_historical_cwet_support")
    if pairs["wet"].nunique() < 3:
        return BlockingReference("insufficient_historical_wet_bulb_variation")
    slope, intercept, _, _ = theilslopes(pairs["cwet"], pairs["wet"])
    predicted_cwet = float(intercept + slope * target_wet_bulb)
    if not np.isfinite(predicted_cwet) or not 10.0 <= predicted_cwet <= 45.0:
        return BlockingReference("historical_cwet_mapping_not_credible")
    return CapacityReferenceConditions(
        chwst_c=7.0,
        cwet_c=predicted_cwet,
        outdoor_wet_bulb_c=target_wet_bulb,
        weather_source=f"forecast_wet_bulb_historical_cwet_mapping_n={len(pairs)}",
    )
