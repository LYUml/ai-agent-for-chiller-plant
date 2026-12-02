from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

import pandas as pd

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control_online_recommend_email.load_forecast_accuracy import (  # noqa: E402
    DEFAULT_MATCH_TOLERANCE,
    load_actual_history,
    load_forecast_history,
)


CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ACL_RUNTIME = CURRENT_DIR / "runtime" / "acl"
DEFAULT_BENCHMARK_DIR = DEFAULT_ACL_RUNTIME / "model_benchmark"
DEFAULT_FORECAST_HISTORY = CURRENT_DIR / "runtime" / "load_forecast_24h_history.jsonl"
DEFAULT_ACTUAL_HISTORY = CURRENT_DIR / "runtime" / "recommendation_history.jsonl"
DEFAULT_15MIN_ACTUAL_HISTORY = DEFAULT_ACL_RUNTIME / "online" / "o_acl_15min_cooling_load_history.csv"
DEFAULT_LIVE_24H_MODEL = CURRENT_DIR / "models" / "XGB_24h_96pts_Load_Forecast_HK.pkl"
HK_TZ = "Asia/Hong_Kong"
FORECAST_COLUMNS = [
    "model_id",
    "model_path",
    "model_available",
    "status",
    "error_message",
    "issue_time_utc",
    "issue_time_hkt",
    "target_time_utc",
    "horizon_min",
    "forecast_kw",
    "model_sha256",
    "model_mtime_utc",
    "model_role",
    "model_training_report_path",
    "forecast_created_at_utc",
    "snapshot_id",
    "evaluation_mode",
]
SUMMARY_COLUMNS = [
    "model_id",
    "issue_time_utc",
    "issue_date_hkt",
    "model_path",
    "expected_points",
    "matched_points",
    "coverage_pct",
    "available",
    "reason",
    "mae_kw",
    "rmse_kw",
    "bias_kw",
    "mape_pct",
    "actual_source",
    "quality_status",
    "coverage_threshold_pct",
    "formal_ranking_eligible",
    "evaluation_mode",
    "model_sha256",
    "evaluation_completed_at_utc",
]
HORIZON_COLUMNS = [
    "model_id",
    "issue_time_utc",
    "model_sha256",
    "horizon_min",
    "target_time_utc",
    "actual_time_utc",
    "forecast_kw",
    "actual_kw",
    "error_kw",
    "abs_error_kw",
]

PredictorFactory = Callable[[str | Path], Any]


def _utc_ts(value: Any) -> pd.Timestamp:
    return pd.to_datetime(value, utc=True, errors="coerce")


def _iso_z(value: Any) -> str | None:
    ts = _utc_ts(value)
    if pd.isna(ts):
        return None
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, sort_keys=True, default=str)
        handle.write("\n")


def _read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _upsert_csv(path: Path, new_rows: pd.DataFrame, key_cols: list[str]) -> pd.DataFrame:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_csv(path)
    for frame in (existing, new_rows):
        for col in key_cols:
            if col not in frame.columns:
                frame[col] = "unknown_model_sha" if col == "model_sha256" else ""
            elif col == "model_sha256":
                frame[col] = frame[col].fillna("unknown_model_sha").astype(str)
    if existing.empty:
        out = new_rows.copy()
    elif new_rows.empty:
        out = existing.copy()
    else:
        out = pd.concat([existing, new_rows], ignore_index=True, sort=False)
        out = out.drop_duplicates(subset=key_cols, keep="last")
    if not out.empty:
        sort_cols = [col for col in key_cols if col in out.columns]
        out = out.sort_values(sort_cols).reset_index(drop=True)
    out.to_csv(path, index=False)
    return out


def _persist_immutable_forecasts(path: Path, new_rows: pd.DataFrame) -> pd.DataFrame:
    """Persist forecast tuples first-write-wins; later evaluation never rewrites predictions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_csv(path)
    if existing.empty:
        out = new_rows.copy()
    elif new_rows.empty:
        out = existing.copy()
    else:
        keys = ["model_id", "issue_time_utc", "target_time_utc", "horizon_min", "model_sha256"]
        out = pd.concat([existing, new_rows], ignore_index=True, sort=False)
        out = out.drop_duplicates(subset=keys, keep="first")
    out.to_csv(path, index=False)
    return out


def load_15min_actual_history(path: str | Path) -> pd.DataFrame:
    columns = ["datetime_utc", "load_kw", "load_source", "quality_flag"]
    frame = _read_csv(Path(path))
    if frame.empty or not {"datetime_utc", "load_kw"}.issubset(frame.columns):
        return pd.DataFrame(columns=columns)
    out = frame.copy()
    out["datetime_utc"] = pd.to_datetime(out["datetime_utc"], utc=True, errors="coerce")
    out["load_kw"] = pd.to_numeric(out["load_kw"], errors="coerce")
    if "load_source" not in out:
        out["load_source"] = "15min_cooling_load_history"
    if "quality_flag" not in out:
        out["quality_flag"] = "ok"
    out = out[out["quality_flag"].astype(str).eq("ok")]
    out = out.dropna(subset=["datetime_utc", "load_kw"])
    out = out.sort_values("datetime_utc").drop_duplicates("datetime_utc", keep="last")
    return out[columns].reset_index(drop=True)


def _file_provenance(path: str | Path) -> tuple[str | None, str | None]:
    model_path = Path(path)
    if not model_path.exists():
        return None, None
    digest = hashlib.sha256()
    with model_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    mtime = pd.Timestamp(model_path.stat().st_mtime, unit="s", tz="UTC")
    return digest.hexdigest(), _iso_z(mtime)


def build_model_registry(
    *,
    live_model_path: str | Path = DEFAULT_LIVE_24H_MODEL,
    acl_runtime_dir: str | Path = DEFAULT_ACL_RUNTIME,
) -> list[dict[str, Any]]:
    runtime = Path(acl_runtime_dir)
    specs = [
        ("live_24h", Path(live_model_path), True, "current_live_24h_model"),
        ("h_acl_24h", runtime / "historical" / "H_ACL_XGB_24h_96pts_candidate.pkl", False, "historical_acl_candidate"),
        ("o_acl_24h", runtime / "online" / "O_ACL_XGB_24h_96pts_candidate.pkl", False, "online_acl_candidate"),
        ("hybrid_acl_24h", runtime / "hybrid" / "Hybrid_ACL_XGB_24h_96pts_candidate.pkl", False, "hybrid_acl_candidate"),
        (
            "all_history_24h",
            runtime / "all_history" / "All_History_ACL_XGB_24h_96pts_candidate.pkl",
            False,
            "all_history_candidate",
        ),
    ]
    registry: list[dict[str, Any]] = []
    for model_id, path, required, description in specs:
        path = Path(path)
        registry.append(
            {
                "model_id": model_id,
                "model_path": str(path),
                "required": bool(required),
                "description": description,
                "model_role": description,
                "training_report_path": str(path.parent / {
                    "h_acl_24h": "h_acl_candidate_training_report.json",
                    "o_acl_24h": "o_acl_candidate_model_report.json",
                    "hybrid_acl_24h": "hybrid_acl_candidate_model_report.json",
                    "all_history_24h": "all_history_training_report.json",
                }.get(model_id, "")) if model_id != "live_24h" else None,
                "available": bool(path.exists()),
                "unavailable_reason": None if path.exists() else "model_file_missing",
            }
        )
    return registry


def forecast_input_records(forecast_history_path: str | Path) -> list[dict[str, Any]]:
    rows = load_forecast_history(forecast_history_path)
    candidates: list[dict[str, Any]] = []
    for row in rows:
        forecast_input = row.get("forecast_input") or row.get("load_pred_24h_input") or {}
        if not isinstance(forecast_input, dict):
            continue
        snapshot = forecast_input.get("row_snapshot")
        if not isinstance(snapshot, dict) or not snapshot:
            continue
        issue_time = _iso_z(row.get("issue_time_utc") or row.get("data_time_utc") or snapshot.get("datetime_utc"))
        snapshot_time = _iso_z(snapshot.get("datetime_utc") or row.get("issue_time_utc") or row.get("data_time_utc"))
        if issue_time is None or snapshot_time is None:
            continue
        candidates.append(
            {
                "issue_time_utc": issue_time,
                "snapshot_time_utc": snapshot_time,
                "row_snapshot": dict(snapshot),
                "forecast_input": forecast_input,
                "source_record": row,
            }
        )
    if not candidates:
        return []
    candidates.sort(key=lambda item: _utc_ts(item["issue_time_utc"]))
    return candidates


def latest_forecast_input_record(forecast_history_path: str | Path) -> dict[str, Any] | None:
    candidates = forecast_input_records(forecast_history_path)
    if not candidates:
        return None
    return candidates[-1]


def select_forecast_input_records(
    forecast_history_path: str | Path,
    *,
    as_of_utc: Any,
    backfill_days: int = 0,
) -> list[dict[str, Any]]:
    candidates = forecast_input_records(forecast_history_path)
    if not candidates:
        return []
    if int(backfill_days) <= 0:
        return [candidates[-1]]

    as_of = _utc_ts(as_of_utc)
    start = as_of - pd.Timedelta(days=int(backfill_days))
    by_date: dict[str, dict[str, Any]] = {}
    for record in candidates:
        issue = _utc_ts(record["issue_time_utc"])
        if pd.isna(issue) or issue < start or issue > as_of:
            continue
        issue_date_hkt = issue.tz_convert(HK_TZ).strftime("%Y-%m-%d")
        existing = by_date.get(issue_date_hkt)
        if existing is None or issue > _utc_ts(existing["issue_time_utc"]):
            by_date[issue_date_hkt] = record
    return sorted(by_date.values(), key=lambda item: _utc_ts(item["issue_time_utc"]))


def _default_predictor_factory(model_path: str | Path) -> Any:
    from control_online_recommend_email.models.load_forecaster import XGBLoadForecaster

    return XGBLoadForecaster(str(model_path))


def _prediction_values(prediction: dict[str, Any]) -> list[float]:
    values = prediction.get("load_pred_seq_kw") or prediction.get("load_pred_24h_seq_kw") or []
    out: list[float] = []
    for value in values:
        safe = _finite_float(value)
        if safe is not None:
            out.append(safe)
    return out


def _prediction_target_minutes(prediction: dict[str, Any], count: int) -> list[int]:
    explicit = prediction.get("target_minutes")
    if isinstance(explicit, Iterable) and not isinstance(explicit, (str, bytes)):
        minutes: list[int] = []
        for value in explicit:
            safe = _finite_float(value)
            if safe is not None:
                minutes.append(int(round(safe)))
        if len(minutes) >= count:
            return minutes[:count]
    dt_s = _finite_float(prediction.get("load_pred_dt_s") or prediction.get("load_pred_24h_dt_s")) or 900.0
    step_min = max(int(round(dt_s / 60.0)), 1)
    return [step_min * (idx + 1) for idx in range(count)]


def generate_shadow_forecasts(
    *,
    input_record: dict[str, Any],
    model_registry: list[dict[str, Any]],
    predictor_factory: PredictorFactory | None = None,
    evaluation_mode: str = "prospective_online",
    forecast_created_at_utc: Any | None = None,
) -> pd.DataFrame:
    factory = predictor_factory or _default_predictor_factory
    issue_time = _utc_ts(input_record["issue_time_utc"])
    created_at = _iso_z(forecast_created_at_utc or pd.Timestamp.utcnow())
    row_snapshot = dict(input_record["row_snapshot"])
    rows: list[dict[str, Any]] = []
    for model_info in model_registry:
        model_id = str(model_info["model_id"])
        model_path = str(model_info["model_path"])
        model_sha256, model_mtime_utc = _file_provenance(model_path)
        model_role = model_info.get("model_role") or model_info.get("description")
        training_report = model_info.get("training_report_path")
        snapshot_seed = f"{model_id}|{_iso_z(issue_time)}|{model_sha256 or 'missing'}"
        snapshot_id = hashlib.sha256(snapshot_seed.encode("utf-8")).hexdigest()[:24]
        provenance = {
            "model_sha256": model_sha256,
            "model_mtime_utc": model_mtime_utc,
            "model_role": model_role,
            "model_training_report_path": training_report,
            "forecast_created_at_utc": created_at,
            "snapshot_id": snapshot_id,
            "evaluation_mode": evaluation_mode,
        }
        if not bool(model_info.get("available")):
            rows.append(
                {
                    "model_id": model_id,
                    "model_path": model_path,
                    "model_available": False,
                    "status": "unavailable",
                    "error_message": model_info.get("unavailable_reason") or "model_unavailable",
                    "issue_time_utc": _iso_z(issue_time),
                    "issue_time_hkt": issue_time.tz_convert(HK_TZ).strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "target_time_utc": None,
                    "horizon_min": None,
                    "forecast_kw": None,
                    **provenance,
                }
            )
            continue
        try:
            predictor = factory(model_path)
            prediction = predictor.predict_from_row(row_snapshot)
            values = _prediction_values(prediction)
            minutes = _prediction_target_minutes(prediction, len(values))
            if not values:
                raise ValueError("prediction returned no valid load sequence")
            for horizon_min, forecast_kw in zip(minutes, values):
                target_time = issue_time + pd.Timedelta(minutes=int(horizon_min))
                rows.append(
                    {
                        "model_id": model_id,
                        "model_path": model_path,
                        "model_available": True,
                        "status": "ok",
                        "error_message": None,
                        "issue_time_utc": _iso_z(issue_time),
                        "issue_time_hkt": issue_time.tz_convert(HK_TZ).strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "target_time_utc": _iso_z(target_time),
                        "horizon_min": int(horizon_min),
                        "forecast_kw": float(forecast_kw),
                        **provenance,
                    }
                )
        except Exception as exc:
            rows.append(
                {
                    "model_id": model_id,
                    "model_path": model_path,
                    "model_available": True,
                    "status": "error",
                    "error_message": str(exc),
                    "issue_time_utc": _iso_z(issue_time),
                    "issue_time_hkt": issue_time.tz_convert(HK_TZ).strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "target_time_utc": None,
                    "horizon_min": None,
                    "forecast_kw": None,
                    **provenance,
                }
            )
    return pd.DataFrame(rows, columns=FORECAST_COLUMNS)


def forecast_file_path(output_dir: str | Path, issue_time_utc: Any) -> Path:
    issue = _utc_ts(issue_time_utc)
    issue_hkt_date = issue.tz_convert(HK_TZ).strftime("%Y-%m-%d")
    return Path(output_dir) / "shadow_forecasts" / f"{issue_hkt_date}_model_forecasts.csv"


def _completed_ok_forecasts(forecast_rows: pd.DataFrame, as_of_utc: Any) -> pd.DataFrame:
    if forecast_rows.empty:
        return pd.DataFrame(columns=FORECAST_COLUMNS)
    work = forecast_rows.copy()
    work = work[work.get("status").astype(str).eq("ok")]
    work["target_time_utc"] = pd.to_datetime(work["target_time_utc"], utc=True, errors="coerce")
    work["forecast_kw"] = pd.to_numeric(work["forecast_kw"], errors="coerce")
    work["horizon_min"] = pd.to_numeric(work["horizon_min"], errors="coerce")
    if "model_sha256" not in work.columns:
        work["model_sha256"] = "unknown_model_sha"
    work["model_sha256"] = work["model_sha256"].fillna("unknown_model_sha").astype(str)
    work = work.dropna(subset=["issue_time_utc", "target_time_utc", "forecast_kw", "horizon_min"])
    if work.empty:
        return work
    as_of = _utc_ts(as_of_utc)
    completed_keys: list[tuple[str, str, str]] = []
    for key, group in work.groupby(["model_id", "issue_time_utc", "model_sha256"], sort=False):
        if group["target_time_utc"].max() <= as_of:
            completed_keys.append((str(key[0]), str(key[1]), str(key[2])))
    if not completed_keys:
        return work.iloc[0:0].copy()
    key_frame = pd.DataFrame(completed_keys, columns=["model_id", "issue_time_utc", "model_sha256"])
    return work.merge(key_frame, on=["model_id", "issue_time_utc", "model_sha256"], how="inner")


def _match_actual(group: pd.DataFrame, actual_history: pd.DataFrame, tolerance: pd.Timedelta) -> pd.DataFrame:
    if group.empty or actual_history.empty:
        return pd.DataFrame()
    forecast = group[["target_time_utc", "forecast_kw", "horizon_min"]].copy()
    forecast["target_time_utc"] = pd.to_datetime(forecast["target_time_utc"], utc=True, errors="coerce")
    forecast = forecast.dropna(subset=["target_time_utc"]).sort_values("target_time_utc").reset_index(drop=True)
    actual = actual_history.rename(columns={"datetime_utc": "actual_time_utc", "load_kw": "actual_kw"}).copy()
    actual["actual_time_utc"] = pd.to_datetime(actual["actual_time_utc"], utc=True, errors="coerce")
    actual["actual_kw"] = pd.to_numeric(actual["actual_kw"], errors="coerce")
    actual = actual.dropna(subset=["actual_time_utc", "actual_kw"]).sort_values("actual_time_utc")
    if actual.empty:
        return pd.DataFrame()
    candidates: list[tuple[pd.Timedelta, int, int]] = []
    for f_idx, target in enumerate(forecast["target_time_utc"]):
        deltas = (actual["actual_time_utc"] - target).abs()
        for a_idx, delta in deltas.items():
            if delta <= tolerance:
                candidates.append((delta, f_idx, int(a_idx)))
    used_forecast: set[int] = set()
    used_actual: set[int] = set()
    pairs: list[dict[str, Any]] = []
    for _, f_idx, a_idx in sorted(candidates, key=lambda item: (item[0], item[1], item[2])):
        if f_idx in used_forecast or a_idx in used_actual:
            continue
        used_forecast.add(f_idx)
        used_actual.add(a_idx)
        row = forecast.iloc[f_idx].to_dict()
        actual_row = actual.loc[a_idx]
        row.update({
            "actual_time_utc": actual_row["actual_time_utc"],
            "actual_kw": actual_row["actual_kw"],
            "load_source": actual_row.get("load_source", "unknown"),
            "quality_flag": actual_row.get("quality_flag", "unknown"),
        })
        pairs.append(row)
    return pd.DataFrame(pairs)


def _mape_pct(forecast_kw: pd.Series, actual_kw: pd.Series) -> float | None:
    actual = pd.to_numeric(actual_kw, errors="coerce")
    forecast = pd.to_numeric(forecast_kw, errors="coerce")
    valid = actual > 0
    if not valid.any():
        return None
    return float(((forecast[valid] - actual[valid]).abs() / actual[valid]).mean() * 100.0)


def _summary_metrics(
    *,
    model_id: str,
    issue_time_utc: str,
    model_path: str,
    expected_points: int,
    matched: pd.DataFrame,
    evaluation_mode: str = "prospective_online",
    model_sha256: str | None = None,
    coverage_threshold_pct: float = 90.0,
    evaluated_at_utc: Any | None = None,
) -> dict[str, Any]:
    matched_points = int(len(matched))
    coverage_pct = float(matched_points / expected_points * 100.0) if expected_points else 0.0
    base = {
        "model_id": model_id,
        "issue_time_utc": issue_time_utc,
        "issue_date_hkt": _utc_ts(issue_time_utc).tz_convert(HK_TZ).strftime("%Y-%m-%d"),
        "model_path": model_path,
        "expected_points": int(expected_points),
        "matched_points": matched_points,
        "coverage_pct": coverage_pct,
        "available": bool(matched_points > 0),
        "actual_source": ",".join(sorted(set(matched.get("load_source", pd.Series(dtype=str)).dropna().astype(str)))) or "unknown",
        "quality_status": "ok" if matched_points else "no_actual",
        "coverage_threshold_pct": float(coverage_threshold_pct),
        "formal_ranking_eligible": bool(coverage_pct >= coverage_threshold_pct and evaluation_mode == "prospective_online"),
        "evaluation_mode": evaluation_mode,
        "model_sha256": model_sha256,
        "evaluation_completed_at_utc": _iso_z(evaluated_at_utc or pd.Timestamp.utcnow()),
    }
    if matched.empty:
        base.update(
            {
                "reason": "no_matched_actual_load_data",
                "mae_kw": None,
                "rmse_kw": None,
                "bias_kw": None,
                "mape_pct": None,
            }
        )
        return base
    error = pd.to_numeric(matched["forecast_kw"], errors="coerce") - pd.to_numeric(matched["actual_kw"], errors="coerce")
    base.update(
        {
            "reason": None,
            "mae_kw": float(error.abs().mean()),
            "rmse_kw": float((error.pow(2).mean()) ** 0.5),
            "bias_kw": float(error.mean()),
            "mape_pct": _mape_pct(matched["forecast_kw"], matched["actual_kw"]),
        }
    )
    return base


def evaluate_forecast_rows(
    forecast_rows: pd.DataFrame,
    actual_history: pd.DataFrame,
    *,
    as_of_utc: Any | None = None,
    tolerance: pd.Timedelta = pd.Timedelta(minutes=8),
    coverage_threshold_pct: float = 90.0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    as_of = _utc_ts(as_of_utc or pd.Timestamp.utcnow())
    completed = _completed_ok_forecasts(forecast_rows, as_of)
    summary_rows: list[dict[str, Any]] = []
    horizon_rows: list[dict[str, Any]] = []
    if completed.empty:
        return pd.DataFrame(columns=SUMMARY_COLUMNS), pd.DataFrame(columns=HORIZON_COLUMNS)

    for (model_id, issue_time, model_sha256), group in completed.groupby(["model_id", "issue_time_utc", "model_sha256"], sort=True):
        group = group.sort_values("target_time_utc")
        model_path = str(group["model_path"].dropna().iloc[0]) if "model_path" in group and group["model_path"].notna().any() else ""
        matched = _match_actual(group, actual_history, tolerance=tolerance)
        evaluation_mode = str(group.get("evaluation_mode", pd.Series(["prospective_online"])).iloc[0])
        summary_rows.append(
            _summary_metrics(
                model_id=str(model_id),
                issue_time_utc=str(issue_time),
                model_path=model_path,
                expected_points=int(len(group)),
                matched=matched,
                evaluation_mode=evaluation_mode,
                model_sha256=model_sha256,
                coverage_threshold_pct=coverage_threshold_pct,
                evaluated_at_utc=as_of,
            )
        )
        if matched.empty:
            continue
        matched = matched.copy()
        matched["error_kw"] = matched["forecast_kw"] - matched["actual_kw"]
        for _, row in matched.iterrows():
            horizon_rows.append(
                {
                    "model_id": str(model_id),
                    "issue_time_utc": str(issue_time),
                    "model_sha256": str(model_sha256),
                    "horizon_min": int(row["horizon_min"]),
                    "target_time_utc": _iso_z(row["target_time_utc"]),
                    "actual_time_utc": _iso_z(row["actual_time_utc"]),
                    "forecast_kw": float(row["forecast_kw"]),
                    "actual_kw": float(row["actual_kw"]),
                    "error_kw": float(row["error_kw"]),
                    "abs_error_kw": float(abs(row["error_kw"])),
                }
            )
    summary = pd.DataFrame(summary_rows, columns=SUMMARY_COLUMNS)
    if not summary.empty and "available" in summary.columns:
        summary["available"] = summary["available"].astype(object)
    return summary, pd.DataFrame(horizon_rows, columns=HORIZON_COLUMNS)


def _load_all_forecast_csvs(output_dir: Path) -> pd.DataFrame:
    files = sorted((output_dir / "shadow_forecasts").glob("*_model_forecasts.csv"))
    frames = [_read_csv(path) for path in files]
    frames = [frame for frame in frames if not frame.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True, sort=False)


def _write_ranking(path: Path, summary: pd.DataFrame, registry: list[dict[str, Any]], as_of_utc: Any) -> dict[str, Any]:
    if summary.empty:
        payload = {
            "created_at_utc": _iso_z(as_of_utc),
            "latest_issue_time_utc": None,
            "ranking": [],
            "unavailable_models": [
                {
                    "model_id": item["model_id"],
                    "model_path": item["model_path"],
                    "reason": item.get("unavailable_reason") or "not_evaluated_yet",
                }
                for item in registry
                if not bool(item.get("available"))
            ],
        }
        _write_json(path, payload)
        return payload

    available = summary[summary["available"].astype(bool)].copy()
    if "formal_ranking_eligible" in available:
        eligible = available["formal_ranking_eligible"].astype(str).str.lower().isin({"true", "1"})
        available = available[eligible]
    if available.empty:
        latest_issue = str(summary["issue_time_utc"].max()) if "issue_time_utc" in summary else None
        ranking_rows: list[dict[str, Any]] = []
    else:
        latest_issue = str(available["issue_time_utc"].max())
        latest = available[available["issue_time_utc"].astype(str).eq(latest_issue)].copy()
        latest["mae_kw"] = pd.to_numeric(latest["mae_kw"], errors="coerce")
        latest["rmse_kw"] = pd.to_numeric(latest["rmse_kw"], errors="coerce")
        latest = latest.sort_values(["mae_kw", "rmse_kw", "model_id"], na_position="last")
        ranking_rows = latest.to_dict(orient="records")

    evaluated_ids = {str(row.get("model_id")) for row in ranking_rows}
    unavailable = []
    for item in registry:
        model_id = str(item["model_id"])
        if model_id in evaluated_ids:
            continue
        reason = item.get("unavailable_reason") if not bool(item.get("available")) else "not_evaluated_for_latest_issue"
        unavailable.append({"model_id": model_id, "model_path": item["model_path"], "reason": reason})

    payload = {
        "created_at_utc": _iso_z(as_of_utc),
        "latest_issue_time_utc": latest_issue,
        "ranking": ranking_rows,
        "unavailable_models": unavailable,
    }
    _write_json(path, payload)
    return payload


def run_benchmark(
    *,
    forecast_history_path: str | Path = DEFAULT_FORECAST_HISTORY,
    actual_history_path: str | Path = DEFAULT_ACTUAL_HISTORY,
    actual_15min_history_path: str | Path | None = DEFAULT_15MIN_ACTUAL_HISTORY,
    output_dir: str | Path = DEFAULT_BENCHMARK_DIR,
    model_registry: list[dict[str, Any]] | None = None,
    predictor_factory: PredictorFactory | None = None,
    as_of_utc: Any | None = None,
    skip_forecast_generation: bool = False,
    skip_evaluation: bool = False,
    backfill_days: int = 0,
) -> dict[str, Any]:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    registry = model_registry or build_model_registry(acl_runtime_dir=out_dir.parent)
    as_of = _utc_ts(as_of_utc or pd.Timestamp.utcnow())
    generated_rows = pd.DataFrame()
    forecast_path: Path | None = None

    input_records = select_forecast_input_records(
        forecast_history_path,
        as_of_utc=as_of,
        backfill_days=int(backfill_days),
    )
    if not input_records and not skip_forecast_generation:
        _write_ranking(out_dir / "latest_model_ranking.json", pd.DataFrame(), registry, as_of)
        return {
            "status": "no_forecast_input_snapshot",
            "forecast_rows": 0,
            "summary_rows": 0,
            "horizon_rows": 0,
            "output_dir": str(out_dir),
        }

    forecast_files: list[str] = []
    if input_records and not skip_forecast_generation:
        generated_frames: list[pd.DataFrame] = []
        for input_record in input_records:
            frame = generate_shadow_forecasts(
                input_record=input_record,
                model_registry=registry,
                predictor_factory=predictor_factory,
                evaluation_mode="retrospective_backfill" if int(backfill_days) > 0 else "prospective_online",
                forecast_created_at_utc=as_of,
            )
            generated_frames.append(frame)
            forecast_path = forecast_file_path(out_dir, input_record["issue_time_utc"])
            _persist_immutable_forecasts(forecast_path, frame)
            forecast_files.append(str(forecast_path))
        generated_rows = pd.concat(generated_frames, ignore_index=True, sort=False) if generated_frames else pd.DataFrame()
        forecast_path = Path(forecast_files[-1]) if forecast_files else None

    summary_all = _read_csv(out_dir / "daily_next_day_eval.csv")
    horizon_all = _read_csv(out_dir / "daily_next_day_eval_by_horizon.csv")
    if not skip_evaluation:
        all_forecasts = _load_all_forecast_csvs(out_dir)
        actual_15min_path = Path(actual_15min_history_path) if actual_15min_history_path else None
        if actual_15min_path is not None and actual_15min_path.exists():
            actual_history = load_15min_actual_history(actual_15min_path)
        else:
            actual_history = load_actual_history(actual_history_path)
            if not all_forecasts.empty:
                all_forecasts = all_forecasts.copy()
                all_forecasts["evaluation_mode"] = "diagnostic_hourly_fallback"
        summary, by_horizon = evaluate_forecast_rows(all_forecasts, actual_history, as_of_utc=as_of)
        summary_all = _upsert_csv(
            out_dir / "daily_next_day_eval.csv",
            summary,
            key_cols=["model_id", "issue_time_utc", "model_sha256"],
        )
        horizon_all = _upsert_csv(
            out_dir / "daily_next_day_eval_by_horizon.csv",
            by_horizon,
            key_cols=["model_id", "issue_time_utc", "model_sha256", "horizon_min"],
        )

    ranking = _write_ranking(out_dir / "latest_model_ranking.json", summary_all, registry, as_of)
    return {
        "status": "ok",
        "forecast_rows": int(len(generated_rows)),
        "forecast_file": str(forecast_path) if forecast_path is not None else None,
        "forecast_files": forecast_files,
        "summary_rows": int(len(summary_all)),
        "horizon_rows": int(len(horizon_all)),
        "latest_issue_time_utc": ranking.get("latest_issue_time_utc"),
        "output_dir": str(out_dir),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run shadow next-day benchmarks for Hotel ICON 24h load models.")
    parser.add_argument("--forecast-history", default=str(DEFAULT_FORECAST_HISTORY))
    parser.add_argument("--actual-history", default=str(DEFAULT_ACTUAL_HISTORY))
    parser.add_argument("--actual-15min-history", default=str(DEFAULT_15MIN_ACTUAL_HISTORY))
    parser.add_argument("--output-dir", default=str(DEFAULT_BENCHMARK_DIR))
    parser.add_argument("--acl-runtime-dir", default=str(DEFAULT_ACL_RUNTIME))
    parser.add_argument("--live-model-path", default=str(DEFAULT_LIVE_24H_MODEL))
    parser.add_argument("--as-of-utc", default=None)
    parser.add_argument("--skip-forecast-generation", action="store_true")
    parser.add_argument("--skip-evaluation", action="store_true")
    parser.add_argument(
        "--backfill-days",
        type=int,
        default=0,
        help="Generate one daily shadow forecast per HKT date over the past N days. Scheduler default is latest only.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    registry = build_model_registry(live_model_path=args.live_model_path, acl_runtime_dir=args.acl_runtime_dir)
    result = run_benchmark(
        forecast_history_path=args.forecast_history,
        actual_history_path=args.actual_history,
        actual_15min_history_path=args.actual_15min_history,
        output_dir=args.output_dir,
        model_registry=registry,
        as_of_utc=args.as_of_utc,
        skip_forecast_generation=bool(args.skip_forecast_generation),
        skip_evaluation=bool(args.skip_evaluation),
        backfill_days=int(args.backfill_days),
    )
    print(json.dumps(result, ensure_ascii=True, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
