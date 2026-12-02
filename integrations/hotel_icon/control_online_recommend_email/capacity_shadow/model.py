from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from .types import (
    CapacityEstimate,
    CapacityModel,
    CapacityReferenceConditions,
    CapacityShadowConfig,
    PreparedCapacitySamples,
)


FEATURE_COLUMNS = ("chwst_c", "cwet_c", "outdoor_wet_bulb_c")
REQUIRED_COLUMNS = ("date_hkt", "load_kw", "large_count", "small_count", *FEATURE_COLUMNS)


def _coerce_samples(
    samples: pd.DataFrame | PreparedCapacitySamples,
) -> tuple[pd.DataFrame, int | None, int | None, tuple[str, ...]]:
    if isinstance(samples, PreparedCapacitySamples):
        return (
            samples.accepted.copy(deep=True),
            samples.eligible_days,
            samples.retained_intervals,
            samples.blocking_reasons,
        )
    if not isinstance(samples, pd.DataFrame):
        raise TypeError("samples must be a DataFrame or PreparedCapacitySamples")
    frame = samples.copy(deep=True)
    return frame, None, None, ()


def _validate_frame(frame: pd.DataFrame) -> pd.DataFrame:
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"missing required columns: {', '.join(missing)}")
    if frame.empty:
        return frame
    work = frame.copy(deep=True)
    work["date_hkt"] = pd.to_datetime(work["date_hkt"], errors="coerce").dt.date
    numeric = ("load_kw", "large_count", "small_count", *FEATURE_COLUMNS)
    for column in numeric:
        work[column] = pd.to_numeric(work[column], errors="coerce")
    values = work.loc[:, numeric].to_numpy(dtype=float)
    if work["date_hkt"].isna().any() or not np.isfinite(values).all():
        raise ValueError("samples must contain finite numeric values and valid date_hkt")
    if (work["load_kw"] < 0).any() or (work[["large_count", "small_count"]] < 0).any().any():
        raise ValueError("load and chiller counts must be non-negative")
    if not np.allclose(work[["large_count", "small_count"]], np.round(work[["large_count", "small_count"]])):
        raise ValueError("chiller counts must be integers")
    return work.sort_values(list(REQUIRED_COLUMNS), kind="mergesort").reset_index(drop=True)


def _identifiability(frame: pd.DataFrame) -> tuple[str, tuple[str, ...]]:
    counts = frame[["large_count", "small_count"]].to_numpy(dtype=float)
    if len(counts) == 0:
        return "unavailable", ("no_capacity_samples",)
    if np.linalg.matrix_rank(counts) == 2:
        return "joint_full_rank", ()
    large_only = np.all(counts[:, 1] == 0) and len(np.unique(counts[counts[:, 0] > 0, 0])) >= 2
    small_only = np.all(counts[:, 0] == 0) and len(np.unique(counts[counts[:, 1] > 0, 1])) >= 2
    if large_only:
        return "large_only", ()
    if small_only:
        return "small_only", ()
    return "rank_deficient", ("rank_deficient_large_small_counts",)


def _type_identifiability_reasons(
    identifiability: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if identifiability == "large_only":
        return (), ("small_capacity_not_identified",)
    if identifiability == "small_only":
        return ("large_capacity_not_identified",), ()
    return (), ()


def _design(frame: pd.DataFrame, centering: dict[str, float], identifiability: str) -> np.ndarray:
    offsets = frame.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float) - np.array(
        [centering[name] for name in FEATURE_COLUMNS]
    )
    large = frame["large_count"].to_numpy(dtype=float)
    small = frame["small_count"].to_numpy(dtype=float)
    large_columns = np.column_stack((large, large[:, None] * offsets))
    small_columns = np.column_stack((small, small[:, None] * offsets))
    if identifiability == "joint_full_rank":
        return np.column_stack((large_columns, small_columns))
    return large_columns if identifiability == "large_only" else small_columns


def _design_diagnostics(
    frame: pd.DataFrame,
    centering: dict[str, float],
    identifiability: str,
) -> dict[str, float | int | None]:
    design = _design(frame, centering, identifiability)
    columns = int(design.shape[1])
    rank = int(np.linalg.matrix_rank(design))
    condition = float(np.linalg.cond(design)) if rank == columns else None
    return {"design_rank": rank, "design_columns": columns, "design_condition": condition}


def _design_is_valid(
    diagnostics: dict[str, float | int | None], config: CapacityShadowConfig
) -> bool:
    condition = diagnostics["design_condition"]
    return (
        diagnostics["design_rank"] == diagnostics["design_columns"]
        and condition is not None
        and np.isfinite(condition)
        and condition <= config.design_condition_limit
    )


def _bounds(config: CapacityShadowConfig, identifiability: str) -> list[tuple[float, float]]:
    slope = config.slope_bounds_kw_per_c
    large = [config.large_bounds_kw, slope, slope, slope]
    small = [config.small_bounds_kw, slope, slope, slope]
    if identifiability == "joint_full_rank":
        return large + small
    return large if identifiability == "large_only" else small


def _pinball(residual: np.ndarray, quantile: float) -> np.ndarray:
    return np.where(residual >= 0, quantile * residual, (quantile - 1.0) * residual)


def _sanitize_error(error: BaseException) -> str:
    message = " ".join(str(error).split())
    sanitized = f"{type(error).__name__}: {message}" if message else type(error).__name__
    return sanitized[:240]


def _fit_once(
    frame: pd.DataFrame,
    centering: dict[str, float],
    identifiability: str,
    ridge: float,
    config: CapacityShadowConfig,
) -> np.ndarray:
    design = _design(frame, centering, identifiability)
    target = frame["load_kw"].to_numpy(dtype=float)
    parameter_bounds = _bounds(config, identifiability)
    least_squares, *_ = np.linalg.lstsq(design, target, rcond=None)
    initial = np.array(
        [np.clip(value, low, high) for value, (low, high) in zip(least_squares, parameter_bounds)],
        dtype=float,
    )
    load_scale = max(float(np.mean(np.abs(target))), 1.0)
    slope_scale = max(abs(config.slope_bounds_kw_per_c[0]), abs(config.slope_bounds_kw_per_c[1]))
    slope_indexes = [index for index in range(len(initial)) if index % 4 != 0]

    def objective(parameters: np.ndarray) -> float:
        loss = float(np.mean(_pinball(target - design @ parameters, config.quantile))) / load_scale
        penalty = ridge * 1e-3 * float(np.mean((parameters[slope_indexes] / slope_scale) ** 2))
        return loss + penalty

    result = minimize(
        objective,
        initial,
        method="Powell",
        bounds=parameter_bounds,
        options={"xtol": 1e-8, "ftol": 1e-10, "maxiter": 5000},
    )
    if not result.success or not np.isfinite(result.x).all():
        raise RuntimeError(f"capacity optimization failed: {result.message}")
    return np.asarray(result.x, dtype=float)


def _validation(
    frame: pd.DataFrame,
    identifiability: str,
    config: CapacityShadowConfig,
) -> tuple[float | None, dict[str, object]]:
    dates = sorted(frame["date_hkt"].unique())
    fold_count = min(3, max(0, len(dates) - 1))
    fold_specs: list[tuple[list[object], list[object], dict[str, float]]] = []
    if fold_count:
        validation_size = max(1, len(dates) // (fold_count + 1))
        for fold_index in range(fold_count):
            validation_start = len(dates) - (fold_count - fold_index) * validation_size
            validation_end = min(len(dates), validation_start + validation_size)
            train_dates = dates[:validation_start]
            validation_dates = dates[validation_start:validation_end]
            if train_dates and validation_dates:
                train_frame = frame[frame["date_hkt"].isin(train_dates)]
                training_centering = {
                    name: float(train_frame[name].mean()) for name in FEATURE_COLUMNS
                }
                training_design = _design_diagnostics(
                    train_frame, training_centering, identifiability
                )
                if (
                    _identifiability(train_frame)[0] == identifiability
                    and _design_is_valid(training_design, config)
                ):
                    fold_specs.append((train_dates, validation_dates, training_centering))

    if not fold_specs:
        return None, {
            "selection_method": "chronological_date_blocks",
            "ridge_scores": {},
            "normalized_pinball": None,
            "folds": [],
            "optimization_failures": [],
            "blocking_reason": "no_valid_chronological_validation_fold",
        }

    ridge_scores: dict[str, float | None] = {}
    fold_records_by_ridge: dict[float, list[dict[str, object]]] = {}
    optimization_failures: list[dict[str, object]] = []
    for ridge in config.ridge_candidates:
        records: list[dict[str, object]] = []
        scores: list[float] = []
        for fold_index, (train_dates, validation_dates, training_centering) in enumerate(
            fold_specs
        ):
            train = frame[frame["date_hkt"].isin(train_dates)]
            validation = frame[frame["date_hkt"].isin(validation_dates)]
            try:
                parameters = _fit_once(train, training_centering, identifiability, ridge, config)
            except Exception as error:
                optimization_failures.append(
                    {
                        "stage": "cv",
                        "ridge": float(ridge),
                        "fold": int(fold_index),
                        "train_end_date": str(train_dates[-1]),
                        "validation_start_date": str(validation_dates[0]),
                        "error": _sanitize_error(error),
                    }
                )
                continue
            residual = validation["load_kw"].to_numpy(dtype=float) - _design(
                validation, training_centering, identifiability
            ) @ parameters
            normalizer = max(float(np.mean(np.abs(validation["load_kw"]))), 1.0)
            score = float(np.mean(_pinball(residual, config.quantile))) / normalizer
            scores.append(score)
            records.append(
                {
                    "train_start_date": str(train_dates[0]),
                    "train_end_date": str(train_dates[-1]),
                    "validation_start_date": str(validation_dates[0]),
                    "validation_end_date": str(validation_dates[-1]),
                    "training_centering": training_centering,
                    "normalized_pinball": score,
                }
            )
        mean_score = (
            float(np.mean(scores)) if len(scores) == len(fold_specs) else None
        )
        ridge_scores[str(ridge)] = mean_score
        fold_records_by_ridge[ridge] = records
    valid_ridges = [ridge for ridge in config.ridge_candidates if ridge_scores[str(ridge)] is not None]
    if not valid_ridges:
        return None, {
            "selection_method": "chronological_date_blocks",
            "ridge_scores": ridge_scores,
            "normalized_pinball": None,
            "folds": [],
            "optimization_failures": optimization_failures,
            "blocking_reason": "optimization_failed",
        }
    selected = min(valid_ridges, key=lambda value: (ridge_scores[str(value)], value))
    return selected, {
        "selection_method": "chronological_date_blocks",
        "ridge_scores": ridge_scores,
        "normalized_pinball": ridge_scores[str(selected)],
        "folds": fold_records_by_ridge[selected],
        "optimization_failures": optimization_failures,
    }


def _coefficient_dict(parameters: Sequence[float], identifiability: str) -> dict[str, list[float] | None]:
    values = [float(value) for value in parameters]
    if identifiability == "joint_full_rank":
        return {"large": values[:4], "small": values[4:]}
    if identifiability == "large_only":
        return {"large": values, "small": None}
    return {"large": None, "small": values}


def _response_adjusted_support(
    coefficients: dict[str, list[float] | None],
    frame: pd.DataFrame,
    centering: dict[str, float],
    config: CapacityShadowConfig,
) -> tuple[
    dict[str, list[float] | None],
    dict[str, object],
    dict[str, tuple[str, ...]],
]:
    offsets = frame.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float) - np.array(
        [centering[name] for name in FEATURE_COLUMNS]
    )
    capacities: dict[str, np.ndarray | None] = {}
    for kind in ("large", "small"):
        coefficient = coefficients[kind]
        if coefficient is None:
            capacities[kind] = None
        else:
            capacities[kind] = coefficient[0] + offsets @ np.asarray(coefficient[1:])

    large_capacity = capacities["large"]
    small_capacity = capacities["small"]
    large_count = frame["large_count"].to_numpy(dtype=float)
    small_count = frame["small_count"].to_numpy(dtype=float)
    total_prediction = np.zeros(len(frame), dtype=float)
    if large_capacity is not None:
        total_prediction += large_count * large_capacity
    if small_capacity is not None:
        total_prediction += small_count * small_capacity
    residual = frame["load_kw"].to_numpy(dtype=float) - total_prediction
    valid_total = np.isfinite(total_prediction) & (total_prediction > 0) & np.isfinite(residual)

    envelope: dict[str, list[float] | None] = {"large": None, "small": None}
    diagnostics: dict[str, object] = {
        "method": "response_adjusted_additive_per_unit_proxy",
        "quantiles": [float(config.support_quantiles[0]), float(config.support_quantiles[1])],
    }
    blocking: dict[str, list[str]] = {"large": [], "small": []}
    for kind, count in (("large", large_count), ("small", small_count)):
        capacity = capacities[kind]
        if capacity is None:
            diagnostics[f"{kind}_proxy_count"] = 0
            continue
        active = count > 0
        valid = valid_total & active & np.isfinite(capacity) & (capacity > 0)
        proxy = capacity[valid] + residual[valid] * capacity[valid] / total_prediction[valid]
        proxy = proxy[np.isfinite(proxy) & (proxy > 0)]
        diagnostics[f"{kind}_proxy_count"] = int(len(proxy))
        if len(proxy) < config.minimum_support_proxies:
            blocking[kind].append(f"insufficient_{kind}_support_proxies")
            continue
        quantiles = np.quantile(proxy, config.support_quantiles)
        envelope[kind] = [float(quantiles[0]), float(quantiles[1])]
    return envelope, diagnostics, {
        kind: tuple(reasons) for kind, reasons in blocking.items()
    }


def fit_capacity_model(
    samples: pd.DataFrame | PreparedCapacitySamples,
    config: CapacityShadowConfig,
) -> CapacityModel:
    frame, prepared_days, prepared_retained, prepared_reasons = _coerce_samples(samples)
    frame = _validate_frame(frame)
    eligible_days = (
        prepared_days
        if prepared_days is not None
        else int(frame["date_hkt"].nunique()) if not frame.empty else 0
    )
    reasons = list(prepared_reasons)
    if prepared_retained is not None and prepared_retained != len(frame):
        reasons.append("prepared_retained_intervals_mismatch")
    if eligible_days < config.minimum_eligible_days:
        reasons.append(f"eligible_days_below_{config.minimum_eligible_days}")
    if len(frame) < config.minimum_retained_intervals:
        reasons.append(f"retained_intervals_below_{config.minimum_retained_intervals}")
    identifiability, identifiability_reasons = _identifiability(frame)
    large_type_reasons, small_type_reasons = _type_identifiability_reasons(identifiability)
    reasons.extend(identifiability_reasons)
    reasons = list(dict.fromkeys(reasons))
    centering = {
        name: float(frame[name].mean()) if not frame.empty else 0.0 for name in FEATURE_COLUMNS
    }
    design_metrics: dict[str, float | int | None] = {}
    if not identifiability_reasons and not frame.empty:
        design_metrics = _design_diagnostics(frame, centering, identifiability)
        if not _design_is_valid(design_metrics, config):
            reasons.append("singular_capacity_design")
            reasons = list(dict.fromkeys(reasons))
    if reasons:
        return CapacityModel(
            coefficients={"large": None, "small": None},
            centering=centering,
            selected_ridge=None,
            validation_metrics={
                "selection_method": "chronological_date_blocks",
                "ridge_scores": {},
                "normalized_pinball": None,
                "folds": [],
                "optimization_failures": [],
                **design_metrics,
            },
            identifiability=identifiability,
            blocking_reasons=tuple(reasons),
            large_blocking_reasons=large_type_reasons,
            small_blocking_reasons=small_type_reasons,
            empirical_support_envelope={"large": None, "small": None},
            empirical_support_diagnostics={
                "method": "response_adjusted_additive_per_unit_proxy",
                "large_proxy_count": 0,
                "small_proxy_count": 0,
            },
            eligible_days=eligible_days,
            retained_intervals=len(frame),
            quantile=config.quantile,
            slope_bounds_kw_per_c=config.slope_bounds_kw_per_c,
        )
    selected_ridge, validation = _validation(frame, identifiability, config)
    validation.update(design_metrics)
    if selected_ridge is None:
        validation_blocking_reason = str(
            validation.get("blocking_reason", "no_valid_chronological_validation_fold")
        )
        return CapacityModel(
            coefficients={"large": None, "small": None},
            centering=centering,
            selected_ridge=None,
            validation_metrics=validation,
            identifiability=identifiability,
            blocking_reasons=(validation_blocking_reason,),
            large_blocking_reasons=large_type_reasons,
            small_blocking_reasons=small_type_reasons,
            empirical_support_envelope={"large": None, "small": None},
            empirical_support_diagnostics={
                "method": "response_adjusted_additive_per_unit_proxy",
                "large_proxy_count": 0,
                "small_proxy_count": 0,
            },
            eligible_days=eligible_days,
            retained_intervals=len(frame),
            quantile=config.quantile,
            slope_bounds_kw_per_c=config.slope_bounds_kw_per_c,
        )
    try:
        parameters = _fit_once(frame, centering, identifiability, selected_ridge, config)
    except Exception as error:
        failures = list(validation.get("optimization_failures", []))
        failures.append(
            {
                "stage": "final",
                "ridge": float(selected_ridge),
                "fold": None,
                "error": _sanitize_error(error),
            }
        )
        validation["optimization_failures"] = failures
        validation["blocking_reason"] = "optimization_failed"
        return CapacityModel(
            coefficients={"large": None, "small": None},
            centering=centering,
            selected_ridge=float(selected_ridge),
            validation_metrics=validation,
            identifiability=identifiability,
            blocking_reasons=("optimization_failed",),
            large_blocking_reasons=large_type_reasons,
            small_blocking_reasons=small_type_reasons,
            empirical_support_envelope={"large": None, "small": None},
            empirical_support_diagnostics={
                "method": "response_adjusted_additive_per_unit_proxy",
                "large_proxy_count": 0,
                "small_proxy_count": 0,
            },
            eligible_days=eligible_days,
            retained_intervals=len(frame),
            quantile=config.quantile,
            slope_bounds_kw_per_c=config.slope_bounds_kw_per_c,
        )
    coefficients = _coefficient_dict(parameters, identifiability)
    envelope, support_diagnostics, support_reasons = _response_adjusted_support(
        coefficients, frame, centering, config
    )
    return CapacityModel(
        coefficients=coefficients,
        centering=centering,
        selected_ridge=float(selected_ridge),
        validation_metrics=validation,
        identifiability=identifiability,
        blocking_reasons=(),
        large_blocking_reasons=tuple(
            dict.fromkeys((*large_type_reasons, *support_reasons["large"]))
        ),
        small_blocking_reasons=tuple(
            dict.fromkeys((*small_type_reasons, *support_reasons["small"]))
        ),
        empirical_support_envelope=envelope,
        empirical_support_diagnostics=support_diagnostics,
        eligible_days=eligible_days,
        retained_intervals=len(frame),
        quantile=config.quantile,
        slope_bounds_kw_per_c=config.slope_bounds_kw_per_c,
    )


def _evaluate_type(
    coefficient: list[float] | None,
    envelope: list[float] | None,
    offsets: np.ndarray,
    hard_bounds: tuple[float, float],
) -> tuple[float | None, bool, float | None, list[str]]:
    if coefficient is None or envelope is None:
        return None, False, None, []
    raw = float(coefficient[0] + offsets @ np.asarray(coefficient[1:]))
    supported = float(np.clip(raw, envelope[0], envelope[1]))
    reasons: list[str] = []
    if supported != raw:
        reasons.append("empirical_support_envelope")
    final = float(np.clip(supported, hard_bounds[0], hard_bounds[1]))
    if final != supported:
        reasons.append("hard_bounds")
    return final, bool(reasons), raw, reasons


def evaluate_daily_capacity(
    model: CapacityModel,
    reference: CapacityReferenceConditions,
    config: CapacityShadowConfig,
) -> CapacityEstimate:
    if model.blocking_reasons:
        return CapacityEstimate.unavailable(model.blocking_reasons)
    reference_values = np.array(
        [reference.chwst_c, reference.cwet_c, reference.outdoor_wet_bulb_c], dtype=float
    )
    if not np.isfinite(reference_values).all() or not reference.weather_source:
        return CapacityEstimate.unavailable(("invalid_reference_conditions",))
    offsets = reference_values - np.array([model.centering[name] for name in FEATURE_COLUMNS])
    large, large_clipped, large_raw, large_reasons = _evaluate_type(
        None if model.large_blocking_reasons else model.coefficients["large"],
        None if model.large_blocking_reasons else model.empirical_support_envelope["large"],
        offsets,
        config.large_bounds_kw,
    )
    small, small_clipped, small_raw, small_reasons = _evaluate_type(
        None if model.small_blocking_reasons else model.coefficients["small"],
        None if model.small_blocking_reasons else model.empirical_support_envelope["small"],
        offsets,
        config.small_bounds_kw,
    )
    loss = float(model.validation_metrics.get("normalized_pinball", 1.0))
    any_clip = large_clipped or small_clipped
    any_type_block = bool(model.large_blocking_reasons or model.small_blocking_reasons)
    if (
        model.identifiability == "joint_full_rank"
        and model.eligible_days >= 30
        and model.retained_intervals >= 500
        and not any_clip
        and not any_type_block
        and loss <= 0.10
    ):
        confidence = "high"
    elif (
        model.eligible_days >= 14
        and model.retained_intervals >= 200
        and not any_clip
        and not any_type_block
        and loss <= 0.20
    ):
        confidence = "medium"
    else:
        confidence = "low"
    diagnostics = {
        "weather_source": reference.weather_source,
        "identifiability": model.identifiability,
        "selected_ridge": model.selected_ridge,
        "normalized_pinball": loss,
        "eligible_days": model.eligible_days,
        "retained_intervals": model.retained_intervals,
        "large_raw_capacity_kw": large_raw,
        "small_raw_capacity_kw": small_raw,
        "large_clip_reasons": large_reasons,
        "small_clip_reasons": small_reasons,
        "large_blocking_reasons": list(model.large_blocking_reasons),
        "small_blocking_reasons": list(model.small_blocking_reasons),
    }
    return CapacityEstimate(large, small, large_clipped, small_clipped, confidence, diagnostics)
