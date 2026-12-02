from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import tempfile
import uuid
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from .types import DailyCapacityRecord


REQUIRED_CALENDAR_DAYS = 7
EXPECTED_HOURLY_DECISIONS_PER_DAY = 24
# The online runner is hourly. Seventeen unique compared hours are the smallest
# integer count meeting the existing 70% completeness convention (17/24).
MINIMUM_VALID_COMPARED_HOURS_PER_DAY = 17
MINIMUM_UTILIZATION_PAIR_HOURS_PER_DAY = 17
HKT = ZoneInfo("Asia/Hong_Kong")
TIMING_CLASSES = (
    "add_earlier",
    "add_later",
    "reduce_earlier",
    "reduce_later",
    "unchanged",
)


class IncompleteCapacityShadowReview(RuntimeError):
    """Raised when a complete seven-day review cannot be supported."""


class CapacityShadowReviewIntegrityError(RuntimeError):
    """Raised when a committed review bundle cannot be authenticated."""


def _canonical_json(payload: Mapping[str, object]) -> str:
    return json.dumps(
        dict(payload),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_text_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _record_hash(record: DailyCapacityRecord) -> str:
    return hashlib.sha256(_canonical_json(asdict(record)).encode("utf-8")).hexdigest()


def _read_history(
    path: Path,
    *,
    today_hkt: date,
) -> tuple[dict[str, DailyCapacityRecord], set[str], list[str]]:
    diagnostics: list[str] = []
    grouped: dict[str, dict[str, DailyCapacityRecord]] = {}
    if not path.exists():
        return {}, set(), ["daily_capacity_history_missing"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return {}, set(), [f"daily_capacity_history_read_failed:{type(error).__name__}"]
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("record must be an object")
            record = DailyCapacityRecord(**payload)
        except (json.JSONDecodeError, TypeError, ValueError):
            diagnostics.append(f"corrupt_history_line:{line_number}")
            continue
        if date.fromisoformat(record.effective_date_hkt) > today_hkt:
            diagnostics.append(f"future_history_date:{record.effective_date_hkt}")
            continue
        grouped.setdefault(record.effective_date_hkt, {})[_record_hash(record)] = record
    conflicts = {day for day, payloads in grouped.items() if len(payloads) > 1}
    diagnostics.extend(f"conflicting_history_date:{day}" for day in sorted(conflicts))
    records = {
        day: next(iter(payloads.values()))
        for day, payloads in grouped.items()
        if day not in conflicts
    }
    return records, conflicts, diagnostics


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _positive_finite(value: object) -> float | None:
    number = _finite_number(value)
    return number if number is not None and number > 0 else None


def _valid_capacity_mapping(value: object, *, additive_large_small: bool) -> bool:
    if not isinstance(value, Mapping):
        return False
    required = (
        "one_large_capacity_kw",
        "small_unit_capacity_kw",
        "large_small_capacity_kw",
        "two_large_capacity_kw",
    )
    capacities = {name: _positive_finite(value.get(name)) for name in required}
    if any(capacity is None for capacity in capacities.values()):
        return False
    one_large = float(capacities["one_large_capacity_kw"])
    small = float(capacities["small_unit_capacity_kw"])
    large_small = float(capacities["large_small_capacity_kw"])
    two_large = float(capacities["two_large_capacity_kw"])
    if not math.isclose(two_large, 2.0 * one_large, rel_tol=1e-9, abs_tol=1e-6):
        return False
    if additive_large_small:
        return math.isclose(
            large_small,
            one_large + small,
            rel_tol=1e-9,
            abs_tol=1e-6,
        )
    # The fixed controller intentionally uses a configured combined-tier
    # capacity (2800 kW), not the sum of unit nameplates. Its physical ordering
    # must still be one-large < mixed < two-large.
    return one_large < large_small < two_large


_TIER_WEIGHT = {"one_large": 1, "large_small": 2, "two_large": 3}


def _expected_direction(current: str, target: str) -> str:
    if _TIER_WEIGHT[target] > _TIER_WEIGHT[current]:
        return "up"
    if _TIER_WEIGHT[target] < _TIER_WEIGHT[current]:
        return "down"
    return "hold"


def _valid_decision_summary(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    required = {
        "current_tier",
        "target_tier",
        "current_load_utilization",
        "timing_direction",
        "chws_sp_c",
        "chwst_capacity_screen_outcome",
        "chwst_window_reason",
        "chiller_start",
        "chiller_stop",
    }
    if not required.issubset(value):
        return False
    current = value.get("current_tier")
    target = value.get("target_tier")
    if current not in _TIER_WEIGHT or target not in _TIER_WEIGHT:
        return False
    if value.get("timing_direction") != _expected_direction(str(current), str(target)):
        return False
    utilization = value.get("current_load_utilization")
    if utilization is not None:
        finite_utilization = _finite_number(utilization)
        if finite_utilization is None or finite_utilization < 0:
            return False
    setpoint = value.get("chws_sp_c")
    if setpoint is not None and _finite_number(setpoint) is None:
        return False
    for name in ("chwst_capacity_screen_outcome", "chwst_window_reason"):
        field = value.get(name)
        if field is not None and not isinstance(field, str):
            return False
    for name in ("chiller_start", "chiller_stop"):
        field = value.get(name)
        if not isinstance(field, list) or any(not isinstance(unit, str) or not unit for unit in field):
            return False
    return True


def _timing_classification_from_summaries(
    fixed: Mapping[str, object],
    shadow: Mapping[str, object],
) -> str:
    fixed_direction = str(fixed["timing_direction"])
    shadow_direction = str(shadow["timing_direction"])
    fixed_target = _TIER_WEIGHT[str(fixed["target_tier"])]
    shadow_target = _TIER_WEIGHT[str(shadow["target_tier"])]
    if fixed_target == shadow_target and fixed_direction == shadow_direction:
        return "unchanged"
    if shadow_direction == "up" and fixed_direction != "up":
        return "add_earlier"
    if fixed_direction == "up" and shadow_direction != "up":
        return "add_later"
    if shadow_direction == "down" and fixed_direction != "down":
        return "reduce_earlier"
    if fixed_direction == "down" and shadow_direction != "down":
        return "reduce_later"
    if fixed_direction == shadow_direction == "up":
        return "add_earlier" if shadow_target > fixed_target else "add_later"
    if fixed_direction == shadow_direction == "down":
        return "reduce_earlier" if shadow_target < fixed_target else "reduce_later"
    return "unchanged"


def _validate_compared_payload(payload: Mapping[str, object]) -> bool:
    if payload.get("status") not in (
        "compared",
        "comparison_failed",
        "comparison_skipped",
    ):
        return False
    if payload.get("status") != "compared":
        return True
    fixed = payload.get("fixed")
    shadow = payload.get("shadow")
    if not _valid_decision_summary(fixed) or not _valid_decision_summary(shadow):
        return False
    if not _valid_capacity_mapping(
        payload.get("fixed_capacities"), additive_large_small=False
    ) or not _valid_capacity_mapping(
        payload.get("shadow_capacities"), additive_large_small=True
    ):
        return False
    timing = payload.get("timing_classification")
    if timing not in TIMING_CLASSES or timing != _timing_classification_from_summaries(
        fixed, shadow
    ):
        return False
    tier_differs = payload.get("tier_target_differs")
    chwst_differs = payload.get("chwst_capacity_screen_differs")
    return (
        isinstance(tier_differs, bool)
        and tier_differs == (fixed["target_tier"] != shadow["target_tier"])
        and isinstance(chwst_differs, bool)
        and chwst_differs
        == (
            fixed["chwst_capacity_screen_outcome"]
            != shadow["chwst_capacity_screen_outcome"]
        )
    )


def _has_utilization_pair(payload: Mapping[str, object]) -> bool:
    if payload.get("status") != "compared":
        return False
    fixed = payload.get("fixed")
    shadow = payload.get("shadow")
    if not isinstance(fixed, Mapping) or not isinstance(shadow, Mapping):
        return False
    return (
        _finite_number(fixed.get("current_load_utilization")) is not None
        and _finite_number(shadow.get("current_load_utilization")) is not None
    )


def _read_comparisons(
    path: Path,
    *,
    today_hkt: date,
) -> tuple[list[dict[str, object]], list[str]]:
    diagnostics: list[str] = []
    grouped: dict[str, dict[str, dict[str, object]]] = {}
    if not path.exists():
        return [], ["shadow_comparison_history_missing"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return [], [f"shadow_comparison_history_read_failed:{type(error).__name__}"]
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("comparison must be an object")
        except (json.JSONDecodeError, ValueError):
            diagnostics.append(f"corrupt_comparison_line:{line_number}")
            continue
        if payload.get("control_applied") is not False:
            diagnostics.append(f"unsafe_comparison_control_applied:{line_number}")
            continue
        try:
            comparison_at = datetime.fromisoformat(str(payload["comparison_at_hkt"]))
            if comparison_at.tzinfo is None or comparison_at.utcoffset() is None:
                raise ValueError("comparison timestamp is naive")
            if comparison_at.utcoffset() != timedelta(hours=8):
                raise ValueError("comparison timestamp is not HKT")
            effective_date = date.fromisoformat(str(payload.get("effective_date_hkt", comparison_at.date())))
            if effective_date != comparison_at.date():
                raise ValueError("comparison effective date does not match HKT timestamp")
        except (KeyError, TypeError, ValueError):
            diagnostics.append(f"invalid_comparison_timestamp:{line_number}")
            continue
        normalized = dict(payload)
        normalized["comparison_at_hkt"] = comparison_at.astimezone(HKT).isoformat()
        normalized["effective_date_hkt"] = effective_date.isoformat()
        if not _validate_compared_payload(normalized):
            diagnostics.append(f"invalid_comparison_payload:{line_number}")
            continue
        if effective_date > today_hkt:
            diagnostics.append(f"future_comparison_date:{effective_date.isoformat()}")
            continue
        try:
            payload_hash = hashlib.sha256(
                _canonical_json(normalized).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError):
            diagnostics.append(f"invalid_comparison_payload:{line_number}")
            continue
        grouped.setdefault(normalized["comparison_at_hkt"], {})[payload_hash] = normalized
    comparisons: list[dict[str, object]] = []
    for timestamp in sorted(grouped):
        payloads = grouped[timestamp]
        if len(payloads) > 1:
            diagnostics.append(f"conflicting_comparison_timestamp:{timestamp}")
            continue
        comparisons.append(next(iter(payloads.values())))
    return comparisons, diagnostics


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _decision_aggregate(comparisons: Sequence[Mapping[str, object]]) -> dict[str, object]:
    compared = [item for item in comparisons if item.get("status") == "compared"]
    timing_counts = Counter(str(item.get("timing_classification", "unknown")) for item in compared)
    utilization_deltas: list[float] = []
    fixed_utilizations: list[float] = []
    shadow_utilizations: list[float] = []
    fixed_one_large_capacities: list[float] = []
    shadow_one_large_capacities: list[float] = []
    fixed_small_capacities: list[float] = []
    shadow_small_capacities: list[float] = []
    for item in compared:
        fixed_capacities = item.get("fixed_capacities")
        shadow_capacities = item.get("shadow_capacities")
        if isinstance(fixed_capacities, Mapping) and isinstance(shadow_capacities, Mapping):
            capacity_pairs = (
                (
                    fixed_capacities.get("one_large_capacity_kw"),
                    shadow_capacities.get("one_large_capacity_kw"),
                    fixed_one_large_capacities,
                    shadow_one_large_capacities,
                ),
                (
                    fixed_capacities.get("small_unit_capacity_kw"),
                    shadow_capacities.get("small_unit_capacity_kw"),
                    fixed_small_capacities,
                    shadow_small_capacities,
                ),
            )
            for fixed_value, shadow_value, fixed_values, shadow_values in capacity_pairs:
                fixed_capacity = _finite_number(fixed_value)
                shadow_capacity = _finite_number(shadow_value)
                if fixed_capacity is not None and shadow_capacity is not None:
                    fixed_values.append(fixed_capacity)
                    shadow_values.append(shadow_capacity)
        fixed = item.get("fixed")
        shadow = item.get("shadow")
        if not isinstance(fixed, Mapping) or not isinstance(shadow, Mapping):
            continue
        fixed_value = _finite_number(fixed.get("current_load_utilization"))
        shadow_value = _finite_number(shadow.get("current_load_utilization"))
        if fixed_value is None or shadow_value is None:
            continue
        fixed_utilizations.append(fixed_value)
        shadow_utilizations.append(shadow_value)
        utilization_deltas.append(shadow_value - fixed_value)
    return {
        "decision_record_count": len(comparisons),
        "compared_decision_count": len(compared),
        "comparison_failed_count": sum(item.get("status") == "comparison_failed" for item in comparisons),
        "comparison_skipped_count": sum(item.get("status") == "comparison_skipped" for item in comparisons),
        **{f"{name}_count": timing_counts[name] for name in TIMING_CLASSES},
        "unknown_timing_count": timing_counts["unknown"],
        "tier_target_differs_count": sum(item.get("tier_target_differs") is True for item in compared),
        "chwst_capacity_screen_differs_count": sum(
            item.get("chwst_capacity_screen_differs") is True for item in compared
        ),
        "utilization_pair_count": len(utilization_deltas),
        "mean_fixed_utilization": _mean(fixed_utilizations),
        "mean_shadow_utilization": _mean(shadow_utilizations),
        "mean_shadow_minus_fixed_utilization": _mean(utilization_deltas),
        "max_abs_shadow_minus_fixed_utilization": (
            max((abs(value) for value in utilization_deltas), default=None)
        ),
        "mean_fixed_one_large_capacity_kw": _mean(fixed_one_large_capacities),
        "mean_shadow_one_large_capacity_kw": _mean(shadow_one_large_capacities),
        "mean_fixed_small_unit_capacity_kw": _mean(fixed_small_capacities),
        "mean_shadow_small_unit_capacity_kw": _mean(shadow_small_capacities),
    }


def _missing_daily_row(day: str, *, conflicted: bool) -> dict[str, object]:
    return {
        "effective_date_hkt": day,
        "record_status": "conflicted" if conflicted else "missing",
        "large_capacity_kw": None,
        "small_capacity_kw": None,
        "large_source": None,
        "small_source": None,
        "confidence": None,
        "large_clipped": None,
        "small_clipped": None,
        "eligible_days": None,
        "training_window_days": None,
        "training_day_coverage_ratio": None,
        "sample_count": None,
        "weather_reference_source": None,
        "large_fallback_reason": None,
        "small_fallback_reason": None,
    }


def _daily_row(record: DailyCapacityRecord) -> dict[str, object]:
    coverage = (
        record.eligible_days / record.training_window_days
        if record.training_window_days > 0
        else None
    )
    return {
        "effective_date_hkt": record.effective_date_hkt,
        "record_status": record.status,
        "large_capacity_kw": record.large_capacity_kw,
        "small_capacity_kw": record.small_capacity_kw,
        "large_source": record.large_source,
        "small_source": record.small_source,
        "confidence": record.confidence,
        "large_clipped": record.large_clipped,
        "small_clipped": record.small_clipped,
        "eligible_days": record.eligible_days,
        "training_window_days": record.training_window_days,
        "training_day_coverage_ratio": coverage,
        "sample_count": record.sample_count,
        "weather_reference_source": record.weather_reference_source,
        "large_fallback_reason": record.large_fallback_reason,
        "small_fallback_reason": record.small_fallback_reason,
    }


def _csv_text(rows: Sequence[Mapping[str, object]]) -> str:
    columns = list(rows[0]) if rows else ["effective_date_hkt"]
    from io import StringIO

    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_relative_file(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise CapacityShadowReviewIntegrityError("manifest contains an invalid file path")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise CapacityShadowReviewIntegrityError("manifest contains an unsafe file path")
    resolved_root = root.resolve()
    resolved = (root / relative).resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise CapacityShadowReviewIntegrityError("manifest file escapes review root")
    return resolved


def _restore_canonical(path: Path, prior: bytes | None) -> None:
    if prior is None:
        if path.exists():
            path.unlink()
            _fsync_directory(path.parent)
        return
    _atomic_text_write(path, prior.decode("utf-8"))


def _write_review_bundle(
    root: Path,
    review: dict[str, object],
    csv_rows: Sequence[Mapping[str, object]],
) -> None:
    generation = str(review["report_generation"])
    json_text = json.dumps(
        review,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    csv_text = _csv_text(csv_rows)
    generation_directory = root / "review_generations"
    generation_json = generation_directory / f"seven_day_capacity_review_{generation}.json"
    generation_csv = generation_directory / f"seven_day_capacity_review_{generation}.csv"
    canonical_json = root / "seven_day_capacity_review.json"
    canonical_csv = root / "seven_day_capacity_review.csv"
    manifest_path = root / "seven_day_capacity_review_manifest.json"

    _atomic_text_write(generation_json, json_text)
    _atomic_text_write(generation_csv, csv_text)
    prior_json = canonical_json.read_bytes() if canonical_json.exists() else None
    prior_csv = canonical_csv.read_bytes() if canonical_csv.exists() else None
    manifest = {
        "schema_version": 1,
        "report_generation": generation,
        "json_file": generation_json.relative_to(root).as_posix(),
        "json_sha256": _sha256_text(json_text),
        "csv_file": generation_csv.relative_to(root).as_posix(),
        "csv_sha256": _sha256_text(csv_text),
    }
    try:
        _atomic_text_write(canonical_json, json_text)
        _atomic_text_write(canonical_csv, csv_text)
        _atomic_text_write(
            manifest_path,
            json.dumps(manifest, allow_nan=False, indent=2, sort_keys=True) + "\n",
        )
    except Exception:
        # The manifest remains the authority. Restore convenience paths so a
        # human opening them directly also sees the last committed generation.
        try:
            _restore_canonical(canonical_json, prior_json)
            _restore_canonical(canonical_csv, prior_csv)
        except Exception:
            pass
        raise


def load_capacity_shadow_review(root: str | os.PathLike[str]) -> dict[str, object]:
    """Load only a manifest-committed JSON/CSV generation with verified hashes."""

    root_path = Path(root)
    manifest_path = root_path / "seven_day_capacity_review_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CapacityShadowReviewIntegrityError(
            f"review manifest unavailable: {type(error).__name__}"
        ) from error
    expected_fields = {
        "schema_version",
        "report_generation",
        "json_file",
        "json_sha256",
        "csv_file",
        "csv_sha256",
    }
    if not isinstance(manifest, dict) or set(manifest) != expected_fields:
        raise CapacityShadowReviewIntegrityError("review manifest schema is invalid")
    if manifest.get("schema_version") != 1:
        raise CapacityShadowReviewIntegrityError("review manifest version is unsupported")
    generation = manifest.get("report_generation")
    if not isinstance(generation, str) or not generation:
        raise CapacityShadowReviewIntegrityError("review generation is invalid")
    json_path = _safe_relative_file(root_path, manifest.get("json_file"))
    csv_path = _safe_relative_file(root_path, manifest.get("csv_file"))
    try:
        json_bytes = json_path.read_bytes()
        csv_bytes = csv_path.read_bytes()
    except OSError as error:
        raise CapacityShadowReviewIntegrityError(
            f"committed review artifact unavailable: {type(error).__name__}"
        ) from error
    for name, content, expected_hash in (
        ("json", json_bytes, manifest.get("json_sha256")),
        ("csv", csv_bytes, manifest.get("csv_sha256")),
    ):
        if not isinstance(expected_hash, str) or hashlib.sha256(content).hexdigest() != expected_hash:
            raise CapacityShadowReviewIntegrityError(f"committed review {name} hash mismatch")
    try:
        review = json.loads(json_bytes.decode("utf-8"))
        csv_rows = list(csv.DictReader(csv_bytes.decode("utf-8").splitlines()))
    except (UnicodeDecodeError, json.JSONDecodeError, csv.Error) as error:
        raise CapacityShadowReviewIntegrityError(
            f"committed review cannot be decoded: {type(error).__name__}"
        ) from error
    if not isinstance(review, dict) or review.get("report_generation") != generation:
        raise CapacityShadowReviewIntegrityError("JSON generation does not match manifest")
    if (
        review.get("activation_status") != "not_authorized"
        or review.get("requires_explicit_user_approval") is not True
        or review.get("control_applied") is not False
    ):
        raise CapacityShadowReviewIntegrityError("committed review violates shadow-only status")
    if not csv_rows or any(row.get("report_generation") != generation for row in csv_rows):
        raise CapacityShadowReviewIntegrityError("CSV generation does not match manifest")
    if any(
        row.get("activation_status") != "not_authorized"
        or row.get("control_applied") != "False"
        for row in csv_rows
    ):
        raise CapacityShadowReviewIntegrityError("committed CSV violates shadow-only status")
    return review


def generate_capacity_shadow_review(
    root: str | os.PathLike[str],
    *,
    end_date_hkt: date | str | None = None,
    allow_partial: bool = False,
    now_hkt: datetime | None = None,
) -> dict[str, object]:
    """Build and atomically persist a fail-closed seven-calendar-day review."""

    root_path = Path(root)
    if now_hkt is None:
        effective_now = datetime.now(HKT)
    else:
        if now_hkt.tzinfo is None or now_hkt.utcoffset() is None:
            raise ValueError("now_hkt must be timezone-aware")
        effective_now = now_hkt.astimezone(HKT)
    today_hkt = effective_now.date()
    records, conflicts, history_diagnostics = _read_history(
        root_path / "daily_capacity_history.jsonl",
        today_hkt=today_hkt,
    )
    comparisons, comparison_diagnostics = _read_comparisons(
        root_path / "shadow_decision_comparison.jsonl",
        today_hkt=today_hkt,
    )
    diagnostics = [*history_diagnostics, *comparison_diagnostics]

    candidate_dates = [date.fromisoformat(value) for value in (*records.keys(), *conflicts)]
    if end_date_hkt is None:
        if not candidate_dates:
            end_date = today_hkt
            diagnostics.append("review_end_date_defaulted_without_valid_history")
        else:
            end_date = max(candidate_dates)
    else:
        end_date = (
            end_date_hkt if isinstance(end_date_hkt, date) else date.fromisoformat(end_date_hkt)
        )
    if end_date > today_hkt:
        diagnostics.append(f"future_review_end_date:{end_date.isoformat()}")
    start_date = end_date - timedelta(days=REQUIRED_CALENDAR_DAYS - 1)
    calendar_dates = [
        (start_date + timedelta(days=index)).isoformat()
        for index in range(REQUIRED_CALENDAR_DAYS)
    ]
    daily_rows = [
        _daily_row(records[day])
        if day in records
        else _missing_daily_row(day, conflicted=day in conflicts)
        for day in calendar_dates
    ]
    observed_count = sum(day in records for day in calendar_dates)
    selected_comparisons = [
        item for item in comparisons if item.get("effective_date_hkt") in calendar_dates
    ]
    observed_comparison_dates = {
        str(item.get("effective_date_hkt")) for item in selected_comparisons
    }
    diagnostics.extend(
        f"comparison_day_missing:{day}"
        for day in calendar_dates
        if day not in observed_comparison_dates
    )
    per_day_decisions: dict[str, dict[str, object]] = {}
    for day in calendar_dates:
        day_comparisons = [
            item for item in selected_comparisons if item.get("effective_date_hkt") == day
        ]
        summary = _decision_aggregate(day_comparisons)
        valid_compared_hours = {
            datetime.fromisoformat(str(item["comparison_at_hkt"])).hour
            for item in day_comparisons
            if item.get("status") == "compared"
        }
        utilization_pair_hours = {
            datetime.fromisoformat(str(item["comparison_at_hkt"])).hour
            for item in day_comparisons
            if _has_utilization_pair(item)
        }
        summary.update(
            {
                "expected_hourly_decisions": EXPECTED_HOURLY_DECISIONS_PER_DAY,
                "valid_compared_hours": len(valid_compared_hours),
                "decision_coverage_ratio": (
                    len(valid_compared_hours) / EXPECTED_HOURLY_DECISIONS_PER_DAY
                ),
                "utilization_pair_hours": len(utilization_pair_hours),
                "utilization_pair_coverage_ratio": (
                    len(utilization_pair_hours) / EXPECTED_HOURLY_DECISIONS_PER_DAY
                ),
            }
        )
        per_day_decisions[day] = summary
        if len(valid_compared_hours) < MINIMUM_VALID_COMPARED_HOURS_PER_DAY:
            diagnostics.append(
                f"comparison_coverage_below_{MINIMUM_VALID_COMPARED_HOURS_PER_DAY}:"
                f"{day}:{len(valid_compared_hours)}"
            )
        if len(utilization_pair_hours) < MINIMUM_UTILIZATION_PAIR_HOURS_PER_DAY:
            diagnostics.append(
                f"utilization_coverage_below_{MINIMUM_UTILIZATION_PAIR_HOURS_PER_DAY}:"
                f"{day}:{len(utilization_pair_hours)}"
            )
    for row in daily_rows:
        row.update(per_day_decisions[str(row["effective_date_hkt"])])
    decision_summary = _decision_aggregate(selected_comparisons)
    total_valid_compared_hours = sum(
        int(summary["valid_compared_hours"])
        for summary in per_day_decisions.values()
    )
    total_utilization_pair_hours = sum(
        int(summary["utilization_pair_hours"])
        for summary in per_day_decisions.values()
    )
    total_expected_hourly_decisions = (
        REQUIRED_CALENDAR_DAYS * EXPECTED_HOURLY_DECISIONS_PER_DAY
    )
    decision_summary.update(
        {
            "expected_hourly_decisions": total_expected_hourly_decisions,
            "valid_compared_hours": total_valid_compared_hours,
            "decision_coverage_ratio": (
                total_valid_compared_hours / total_expected_hourly_decisions
            ),
            "utilization_pair_hours": total_utilization_pair_hours,
            "utilization_pair_coverage_ratio": (
                total_utilization_pair_hours / total_expected_hourly_decisions
            ),
        }
    )
    integrity_diagnostics = [
        item
        for item in diagnostics
        if item.startswith(
            (
                "corrupt_",
                "conflicting_",
                "unsafe_",
                "invalid_",
                "daily_capacity_history_",
                "shadow_comparison_history_",
                "comparison_day_missing:",
                "comparison_coverage_below_",
                "utilization_coverage_below_",
                "future_",
            )
        )
    ]
    complete = observed_count == REQUIRED_CALENDAR_DAYS and not integrity_diagnostics
    review_status = "complete" if complete else "partial"
    review: dict[str, object] = {
        "report_generation": uuid.uuid4().hex,
        "review_status": review_status,
        "required_calendar_days": REQUIRED_CALENDAR_DAYS,
        "calendar_days_observed": observed_count,
        "review_start_date_hkt": start_date.isoformat(),
        "review_end_date_hkt": end_date.isoformat(),
        "calendar_dates": calendar_dates,
        "expected_hourly_decisions_per_day": EXPECTED_HOURLY_DECISIONS_PER_DAY,
        "minimum_valid_compared_hours_per_day": MINIMUM_VALID_COMPARED_HOURS_PER_DAY,
        "minimum_decision_coverage_ratio": (
            MINIMUM_VALID_COMPARED_HOURS_PER_DAY / EXPECTED_HOURLY_DECISIONS_PER_DAY
        ),
        "minimum_utilization_pair_hours_per_day": (
            MINIMUM_UTILIZATION_PAIR_HOURS_PER_DAY
        ),
        "minimum_utilization_pair_coverage_ratio": (
            MINIMUM_UTILIZATION_PAIR_HOURS_PER_DAY
            / EXPECTED_HOURLY_DECISIONS_PER_DAY
        ),
        "newly_valid_model_days": sum(
            row.get("large_source") == "daily_model"
            and row.get("small_source") == "daily_model"
            and not row.get("large_clipped")
            and not row.get("small_clipped")
            for row in daily_rows
        ),
        "large_daily_model_days": sum(row.get("large_source") == "daily_model" for row in daily_rows),
        "small_daily_model_days": sum(row.get("small_source") == "daily_model" for row in daily_rows),
        "fallback_or_clipped_days": sum(
            row.get("record_status")
            not in ("shadow_valid", "missing", "conflicted")
            for row in daily_rows
        ),
        "daily_records": daily_rows,
        "decision_summary": decision_summary,
        "diagnostics": diagnostics,
        "activation_status": "not_authorized",
        "requires_explicit_user_approval": True,
        "activation_note": (
            "Seven-day shadow evidence never activates control. A separate explicit user "
            "approval and implementation change are required."
        ),
        "control_applied": False,
    }
    if not complete and not allow_partial:
        raise IncompleteCapacityShadowReview(
            "seven consecutive, integrity-valid HKT daily records and comparison evidence "
            "are required; rerun with --allow-partial for a diagnostic partial review"
        )

    csv_rows = []
    for row in daily_rows:
        csv_rows.append(
            {
                **row,
                "report_generation": review["report_generation"],
                "review_status": review_status,
                "activation_status": "not_authorized",
                "control_applied": False,
            }
        )
    _write_review_bundle(root_path, review, csv_rows)
    return review

