from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


CURRENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ACL_RUNTIME = CURRENT_DIR / "runtime" / "acl"
DEFAULT_SELECTED_WINDOWS = DEFAULT_ACL_RUNTIME / "selected_windows.csv"
DEFAULT_RECOMMENDATION_HISTORY = CURRENT_DIR / "runtime" / "recommendation_history.jsonl"
DEFAULT_OUTPUT_DIR = DEFAULT_ACL_RUNTIME / "online"
DEFAULT_COOLING_LOAD_HISTORY = DEFAULT_OUTPUT_DIR / "o_acl_15min_cooling_load_history.csv"


def _load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    jsonl_path = Path(path)
    if not jsonl_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, sort_keys=True, default=str)
        handle.write("\n")


def _iso(ts: pd.Timestamp) -> str:
    return pd.Timestamp(ts).isoformat()


def expand_training_windows(selected_windows: pd.DataFrame, history_hours: int = 6, horizon_hours: int = 24) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for _, row in selected_windows.iterrows():
        start = pd.to_datetime(row.get("start_utc"), utc=True, errors="coerce")
        end = pd.to_datetime(row.get("end_utc"), utc=True, errors="coerce")
        if pd.isna(start) or pd.isna(end):
            continue
        rows.append(
            {
                "window_label": row.get("window_label", ""),
                "anchor_start_utc": _iso(start),
                "anchor_end_utc": _iso(end),
                "required_start_utc": _iso(start - pd.Timedelta(hours=history_hours)),
                "required_end_utc": _iso(end + pd.Timedelta(hours=horizon_hours)),
                "history_hours": int(history_hours),
                "horizon_hours": int(horizon_hours),
            }
        )
    return pd.DataFrame(rows)


def _recommendation_load_frame(records: list[dict[str, Any]]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for record in records:
        ts = pd.to_datetime(record.get("data_time_utc") or record.get("datetime_utc"), utc=True, errors="coerce")
        load = pd.to_numeric(record.get("load_kw"), errors="coerce")
        if pd.isna(ts) or pd.isna(load):
            continue
        rows.append(
            {
                "datetime_utc": ts,
                "load_kw": float(load),
                "load_source": record.get("load_source") or "recommendation_history_load_kw",
            }
        )
    if not rows:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    return pd.DataFrame(rows).sort_values("datetime_utc").drop_duplicates("datetime_utc").reset_index(drop=True)


def _cooling_load_history_frame(path: str | Path | None) -> pd.DataFrame:
    if not path:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    csv_path = Path(path)
    if not csv_path.exists():
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    df = pd.read_csv(csv_path)
    if "datetime_utc" not in df.columns or "load_kw" not in df.columns:
        return pd.DataFrame(columns=["datetime_utc", "load_kw", "load_source"])
    work = pd.DataFrame(
        {
            "datetime_utc": pd.to_datetime(df["datetime_utc"], utc=True, errors="coerce"),
            "load_kw": pd.to_numeric(df["load_kw"], errors="coerce"),
            "load_source": df.get("load_source", pd.Series(["cooling_load_history"] * len(df))).fillna(
                "cooling_load_history"
            ),
            "quality_flag": df.get("quality_flag", pd.Series(["ok"] * len(df))).fillna("ok"),
        }
    )
    work = work[work["quality_flag"].astype(str).eq("ok")]
    return (
        work.dropna(subset=["datetime_utc", "load_kw"])
        .sort_values("datetime_utc")
        .drop_duplicates("datetime_utc")
        .reset_index(drop=True)[["datetime_utc", "load_kw", "load_source"]]
    )


def _coverage_for_window(load_frame: pd.DataFrame, window: pd.Series) -> dict[str, Any]:
    required_start = pd.to_datetime(window["required_start_utc"], utc=True)
    required_end = pd.to_datetime(window["required_end_utc"], utc=True)
    anchor_end = pd.to_datetime(window["anchor_end_utc"], utc=True)
    subset = load_frame[(load_frame["datetime_utc"] >= required_start) & (load_frame["datetime_utc"] <= required_end)]
    expected_15min = int((required_end - required_start).total_seconds() // (15 * 60)) + 1
    sample_count = int(len(subset))
    if sample_count >= 2:
        deltas = subset["datetime_utc"].sort_values().diff().dropna()
        median_interval_min = float(deltas.median().total_seconds() / 60.0)
    else:
        median_interval_min = None
    sources = sorted(str(value) for value in subset.get("load_source", pd.Series(dtype=str)).dropna().unique())
    return {
        "window_label": window["window_label"],
        "required_start_utc": window["required_start_utc"],
        "required_end_utc": window["required_end_utc"],
        "sample_count": sample_count,
        "expected_15min_count": expected_15min,
        "coverage_ratio": float(sample_count / expected_15min) if expected_15min else 0.0,
        "median_interval_min": median_interval_min,
        "load_sources": ",".join(sources),
        "future_24h_complete": bool(pd.Timestamp.utcnow() >= anchor_end + pd.Timedelta(hours=24)),
        "has_15min_ground_truth": bool(sample_count >= expected_15min * 0.7 and (median_interval_min or 999) <= 20),
    }


def build_online_candidate_update(
    selected_windows_path: str | Path = DEFAULT_SELECTED_WINDOWS,
    recommendation_history_path: str | Path = DEFAULT_RECOMMENDATION_HISTORY,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    cooling_load_history_path: str | Path | None = None,
    as_of_utc: pd.Timestamp | None = None,
) -> dict[str, Any]:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    selected_path = Path(selected_windows_path)
    if selected_path.exists():
        selected = pd.read_csv(selected_path)
    else:
        selected = pd.DataFrame(columns=["window_label", "start_utc", "end_utc", "selected_for_update"])
    if "selected_for_update" in selected.columns:
        selected = selected[selected["selected_for_update"].astype(str).str.lower().isin(["true", "1", "yes"])]
    expanded = expand_training_windows(selected)
    records = _load_jsonl(recommendation_history_path)
    cooling_load_frame = _cooling_load_history_frame(cooling_load_history_path)
    cooling_load_history_used = not cooling_load_frame.empty
    load_frame = cooling_load_frame if cooling_load_history_used else _recommendation_load_frame(records)

    audits: list[dict[str, Any]] = []
    for _, window in expanded.iterrows():
        audit = _coverage_for_window(load_frame, window)
        if as_of_utc is not None:
            anchor_end = pd.to_datetime(window["anchor_end_utc"], utc=True)
            audit["future_24h_complete"] = bool(pd.Timestamp(as_of_utc).tz_convert("UTC") >= anchor_end + pd.Timedelta(hours=24))
        audits.append(audit)
    audit_frame = pd.DataFrame(audits)

    blocked_reasons: list[str] = []
    if expanded.empty:
        blocked_reasons.append("no_selected_windows")
    if not audit_frame.empty and not audit_frame["future_24h_complete"].all():
        blocked_reasons.append("future_24h_not_complete")
    if audit_frame.empty or not audit_frame["has_15min_ground_truth"].all():
        blocked_reasons.append("insufficient_15min_ground_truth")
    if not audit_frame.empty and audit_frame["load_sources"].str.contains("recommendation_history_load_kw", na=False).any():
        blocked_reasons.append("cooling_load_from_recommendation_history_only")

    status = "ready_for_candidate_training" if not blocked_reasons else "pending_or_blocked"
    command = (
        "conda run -n hotel-icon python control_online_recommend_email/train_load_models.py "
        "--no-activate --model-24h-output control_online_recommend_email/runtime/acl/online/"
        "O_ACL_XGB_24h_96pts_candidate.pkl"
    )
    result = {
        "status": status,
        "candidate_training_ran": False,
        "blocked_reasons": blocked_reasons,
        "selected_windows_path": str(selected_windows_path),
        "recommendation_history_path": str(recommendation_history_path),
        "cooling_load_history_path": str(cooling_load_history_path) if cooling_load_history_path else None,
        "cooling_load_history_used": bool(cooling_load_history_used),
        "cooling_load_history_rows": int(len(cooling_load_frame)),
        "output_dir": str(out_dir),
        "recommended_training_command": command,
        "cooling_load_guidance": (
            "Use 15min ground-truth cooling load from Influx primary/backup points when available. "
            "If those points are missing, reconstruct direct_zone_flow_dt from zone flow and deltaT points; "
            "hourly recommendation_history load_kw is acceptable for scoring/audit but not for 24h model training."
        ),
    }

    expanded.to_csv(out_dir / "o_acl_training_windows.csv", index=False)
    audit_frame.to_csv(out_dir / "o_acl_load_coverage_audit.csv", index=False)
    load_frame.to_csv(out_dir / "o_acl_recommendation_load_snapshot.csv", index=False)
    _write_json(out_dir / "o_acl_update_status.json", result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare O-ACL selected-window candidate update artifacts.")
    parser.add_argument("--selected-windows", default=str(DEFAULT_SELECTED_WINDOWS))
    parser.add_argument("--recommendation-history", default=str(DEFAULT_RECOMMENDATION_HISTORY))
    parser.add_argument("--cooling-load-history", default=str(DEFAULT_COOLING_LOAD_HISTORY))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    return parser


def main() -> None:
    args = build_parser().parse_args()
    result = build_online_candidate_update(
        selected_windows_path=args.selected_windows,
        recommendation_history_path=args.recommendation_history,
        cooling_load_history_path=args.cooling_load_history,
        output_dir=args.output_dir,
    )
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
