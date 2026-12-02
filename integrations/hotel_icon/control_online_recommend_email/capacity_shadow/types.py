from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class QueryWindow:
    """A validated half-open UTC query window."""

    start_utc: datetime
    end_utc: datetime

    def __post_init__(self) -> None:
        start = pd.Timestamp(self.start_utc)
        end = pd.Timestamp(self.end_utc)
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("QueryWindow boundaries must be timezone-aware")
        start = start.tz_convert("UTC")
        end = end.tz_convert("UTC")
        if start >= end:
            raise ValueError("QueryWindow start_utc must be before end_utc")
        object.__setattr__(self, "start_utc", start.to_pydatetime())
        object.__setattr__(self, "end_utc", end.to_pydatetime())


@dataclass(frozen=True)
class CapacityShadowConfig:
    training_window_days: int = 60
    minimum_eligible_days: int = 14
    minimum_daily_completeness: float = 0.70
    minimum_group_intervals: int = 8
    minimum_retained_intervals: int = 200
    transition_guard_minutes: int = 30
    high_load_fraction: float = 0.30
    quantile: float = 0.90
    large_bounds_kw: tuple[float, float] = (1800.0, 2462.0)
    small_bounds_kw: tuple[float, float] = (700.0, 1055.0)
    fixed_large_fallback_kw: float = 2200.0
    fixed_small_fallback_kw: float = 1055.0
    ridge_candidates: tuple[float, ...] = (0.01, 0.1, 1.0)
    slope_bounds_kw_per_c: tuple[float, float] = (-150.0, 150.0)
    design_condition_limit: float = 1e8
    support_quantiles: tuple[float, float] = (0.05, 0.95)
    minimum_support_proxies: int = 5

    def __post_init__(self) -> None:
        if self.training_window_days <= 0:
            raise ValueError("training_window_days must be positive")
        if not 0 < self.minimum_eligible_days <= self.training_window_days:
            raise ValueError(
                "minimum_eligible_days must be positive and no greater than training_window_days"
            )
        if not 0 < self.minimum_daily_completeness <= 1:
            raise ValueError("minimum_daily_completeness must be in (0, 1]")
        if self.minimum_group_intervals <= 0:
            raise ValueError("minimum_group_intervals must be positive")
        if self.minimum_retained_intervals <= 0:
            raise ValueError("minimum_retained_intervals must be positive")
        if self.transition_guard_minutes < 0 or self.transition_guard_minutes % 15 != 0:
            raise ValueError(
                "transition_guard_minutes must be non-negative and a multiple of 15"
            )
        if not 0 < self.high_load_fraction <= 1:
            raise ValueError("high_load_fraction must be in (0, 1]")
        if not 0 < self.quantile < 1:
            raise ValueError("quantile must be in (0, 1)")
        self._validate_bounds("large_bounds_kw", self.large_bounds_kw)
        self._validate_bounds("small_bounds_kw", self.small_bounds_kw)
        if not self.large_bounds_kw[0] <= self.fixed_large_fallback_kw <= self.large_bounds_kw[1]:
            raise ValueError("fixed_large_fallback_kw must be within large_bounds_kw")
        if not self.small_bounds_kw[0] <= self.fixed_small_fallback_kw <= self.small_bounds_kw[1]:
            raise ValueError("fixed_small_fallback_kw must be within small_bounds_kw")
        if not self.ridge_candidates or any(
            not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
            for value in self.ridge_candidates
        ):
            raise ValueError("ridge_candidates must contain positive finite values")
        if tuple(sorted(set(self.ridge_candidates))) != self.ridge_candidates:
            raise ValueError("ridge_candidates must be unique and ascending")
        if len(self.slope_bounds_kw_per_c) != 2:
            raise ValueError("slope_bounds_kw_per_c must contain exactly two values")
        low_slope, high_slope = self.slope_bounds_kw_per_c
        if not all(math.isfinite(value) for value in (low_slope, high_slope)):
            raise ValueError("slope_bounds_kw_per_c must contain finite values")
        if low_slope >= high_slope or low_slope > 0 or high_slope < 0:
            raise ValueError("slope_bounds_kw_per_c must straddle zero")
        if not math.isfinite(self.design_condition_limit) or self.design_condition_limit <= 1:
            raise ValueError("design_condition_limit must be finite and greater than 1")
        if len(self.support_quantiles) != 2:
            raise ValueError("support_quantiles must contain exactly two values")
        low_quantile, high_quantile = self.support_quantiles
        if not all(math.isfinite(value) for value in (low_quantile, high_quantile)):
            raise ValueError("support_quantiles must contain finite values")
        if not 0 < low_quantile < high_quantile < 1:
            raise ValueError("support_quantiles must satisfy 0 < low < high < 1")
        if not isinstance(self.minimum_support_proxies, int) or self.minimum_support_proxies <= 0:
            raise ValueError("minimum_support_proxies must be a positive integer")

    @staticmethod
    def _validate_bounds(name: str, bounds: tuple[float, float]) -> None:
        if len(bounds) != 2:
            raise ValueError(f"{name} must contain exactly two values")
        low, high = bounds
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in bounds):
            raise ValueError(f"{name} must contain finite values")
        if low <= 0 or high < low:
            raise ValueError(f"{name} must have low > 0 and high >= low")


@dataclass(frozen=True)
class PreparedCapacitySamples:
    """Owned result frames and eligibility metadata.

    The record itself is frozen, but pandas DataFrames are shallow-mutable.
    Result frames do not alias the input frame; callers should treat them as
    read-only or copy them before applying in-place mutations.
    """

    accepted: pd.DataFrame
    audit: pd.DataFrame
    eligible_days: int
    expected_intervals: int
    retained_intervals: int
    training_eligible: bool
    blocking_reasons: tuple[str, ...]


@dataclass(frozen=True)
class CapacityReferenceConditions:
    chwst_c: float
    cwet_c: float
    outdoor_wet_bulb_c: float
    weather_source: str


@dataclass(frozen=True)
class CapacityEstimate:
    large_capacity_kw: float | None
    small_capacity_kw: float | None
    large_clipped: bool
    small_clipped: bool
    confidence: str
    diagnostics: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def unavailable(cls, reasons: tuple[str, ...] | list[str]) -> "CapacityEstimate":
        return cls(
            large_capacity_kw=None,
            small_capacity_kw=None,
            large_clipped=False,
            small_clipped=False,
            confidence="unavailable",
            diagnostics={"reasons": list(reasons)},
        )


@dataclass(frozen=True)
class DailyCapacityRecord:
    """Immutable, strictly JSON-serializable daily shadow-capacity snapshot."""

    effective_date_hkt: str
    calculated_at_hkt: str
    large_capacity_kw: float
    small_capacity_kw: float
    large_source: str
    small_source: str
    status: str
    training_window_days: int
    eligible_days: int
    sample_count: int
    weather_reference_source: str
    confidence: str
    large_clipped: bool
    small_clipped: bool
    large_fallback_reason: str | None
    small_fallback_reason: str | None
    large_fallback_source_date: str | None
    small_fallback_source_date: str | None
    training_audit_file: str | None = None
    training_audit_sha256: str | None = None
    control_applied: bool = False

    def __post_init__(self) -> None:
        try:
            effective_date = date.fromisoformat(self.effective_date_hkt)
        except (TypeError, ValueError) as error:
            raise ValueError("effective_date_hkt must be an ISO date") from error
        if self.effective_date_hkt != effective_date.isoformat():
            raise ValueError("effective_date_hkt must be a canonical ISO date")
        try:
            calculated_at = datetime.fromisoformat(self.calculated_at_hkt)
        except (TypeError, ValueError) as error:
            raise ValueError("calculated_at_hkt must be an ISO datetime") from error
        if calculated_at.tzinfo is None or calculated_at.utcoffset() is None:
            raise ValueError("calculated_at_hkt must include a timezone offset")
        if calculated_at.utcoffset().total_seconds() != 8 * 60 * 60:
            raise ValueError("calculated_at_hkt must use the HKT +08:00 offset")
        if calculated_at.date() != effective_date:
            raise ValueError("calculated_at_hkt date must match effective_date_hkt")
        for name, value, bounds in (
            ("large_capacity_kw", self.large_capacity_kw, (1800.0, 2462.0)),
            ("small_capacity_kw", self.small_capacity_kw, (700.0, 1055.0)),
        ):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
            if not bounds[0] <= float(value) <= bounds[1]:
                raise ValueError(f"{name} must be within approved bounds")
        for name in ("training_window_days", "eligible_days", "sample_count"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        for name in (
            "large_source",
            "small_source",
            "status",
            "weather_reference_source",
            "confidence",
        ):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("large_clipped", "small_clipped", "control_applied"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        if self.control_applied:
            raise ValueError("capacity shadow records cannot apply control")
        for name in ("large_fallback_reason", "small_fallback_reason"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{name} must be a string or None")
        for name in ("large_fallback_source_date", "small_fallback_source_date"):
            value = getattr(self, name)
            if value is not None:
                try:
                    parsed = date.fromisoformat(value)
                except (TypeError, ValueError) as error:
                    raise ValueError(f"{name} must be an ISO date or None") from error
                if value != parsed.isoformat():
                    raise ValueError(f"{name} must be a canonical ISO date")
        audit_fields_paired = (self.training_audit_file is None) == (
            self.training_audit_sha256 is None
        )
        if not audit_fields_paired:
            raise ValueError("training audit file and sha256 must be paired")
        if self.training_audit_file is not None:
            if not isinstance(self.training_audit_file, str):
                raise ValueError("training_audit_file must be a safe relative path")
            audit_path = PurePosixPath(self.training_audit_file)
            if (
                not self.training_audit_file
                or audit_path.is_absolute()
                or ".." in audit_path.parts
                or "\\" in self.training_audit_file
                or str(audit_path) != self.training_audit_file
            ):
                raise ValueError("training_audit_file must be a safe relative path")
            if (
                not isinstance(self.training_audit_sha256, str)
                or len(self.training_audit_sha256) != 64
                or any(
                    character not in "0123456789abcdef"
                    for character in self.training_audit_sha256
                )
            ):
                raise ValueError("training_audit_sha256 must be a lowercase sha256 hex digest")


@dataclass(frozen=True)
class BlockingReference:
    reason: str


@dataclass(frozen=True)
class DailyJobOutcome:
    status: str
    queried: bool


@dataclass(frozen=True)
class CapacityModel:
    coefficients: dict[str, list[float] | None]
    centering: dict[str, float]
    selected_ridge: float | None
    validation_metrics: dict[str, Any]
    identifiability: str
    blocking_reasons: tuple[str, ...]
    empirical_support_envelope: dict[str, list[float] | None]
    empirical_support_diagnostics: dict[str, Any]
    eligible_days: int
    retained_intervals: int
    quantile: float
    slope_bounds_kw_per_c: tuple[float, float]
    large_blocking_reasons: tuple[str, ...] = ()
    small_blocking_reasons: tuple[str, ...] = ()
