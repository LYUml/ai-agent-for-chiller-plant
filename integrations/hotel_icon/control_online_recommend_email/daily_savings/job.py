from __future__ import annotations

import datetime as dt
import csv
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo

from control_online_recommend_email.daily_savings.models import ReportManifest


HK_TZ = ZoneInfo("Asia/Hong_Kong")


@dataclass(frozen=True)
class AccountingWindow:
    date_key: str
    start: dt.datetime
    stop: dt.datetime


def preceding_hkt_window(now: dt.datetime | None = None) -> AccountingWindow:
    current = now or dt.datetime.now(HK_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=HK_TZ)
    else:
        current = current.astimezone(HK_TZ)
    stop = dt.datetime.combine(current.date(), dt.time.min, tzinfo=HK_TZ)
    start = stop - dt.timedelta(days=1)
    return AccountingWindow(date_key=start.date().isoformat(), start=start, stop=stop)


MANDATORY_CHECKS = {
    "basis_consistency_check",
    "plot_basis_check",
    "reference_physical_score",
    "staging_physics_check",
    "load_normalized_intensity_check",
    "segment_contribution_check",
    "lookup_vs_model_delta_check",
    "water_temperature_logic_check",
    "energy_data_completeness_check",
    "baseline_plan_quality_check",
    "positive_load_staging_check",
}

NOT_APPLICABLE_CHECKS = {"reference_physical_score", "lookup_vs_model_delta_check"}


def run_calculation(command: Sequence[str], *, cwd: Path) -> float:
    started_at = time.time()
    subprocess.run(list(command), cwd=cwd, check=True)
    return started_at


def _number(row: dict[str, str], name: str) -> float | None:
    value = row.get(name, "").strip()
    return float(value) if value else None


def load_report_manifest(
    output_dir: str | Path,
    date_key: str,
    *,
    calculation_started_at: float,
) -> ReportManifest:
    root = Path(output_dir).expanduser().resolve()
    report_path = root / "dashboard_water_temperature_report.png"
    power_report_path = root / "dashboard_power_report.png"
    workbook_path = root / f"Hotel_ICON_Daily_Energy_Savings_{date_key}.xlsx"
    summary_path = root / "dashboard_water_temperature_summary.csv"
    audit_path = root / "self_check_audit.csv"
    reasons: list[str] = []
    core_paths = (report_path, power_report_path, workbook_path, summary_path, audit_path)
    for path in core_paths:
        if not path.is_file():
            reasons.append(f"missing required artifact: {path.name}")
        elif path.stat().st_mtime < calculation_started_at:
            reasons.append(f"stale artifact: {path.name}")

    row: dict[str, str] = {}
    if summary_path.is_file():
        with summary_path.open(newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        matching = [
            item
            for item in rows
            if item.get("controlled_date") == date_key
            or str(item.get("controlled_window", "")).startswith(date_key)
        ]
        if len(matching) != 1:
            reasons.append(f"expected one summary row for {date_key}, found {len(matching)}")
        elif matching:
            row = matching[0]

    audit_status = "fail"
    if audit_path.is_file():
        with audit_path.open(newline="", encoding="utf-8-sig") as handle:
            checks = {item.get("check", ""): item.get("status", "").lower() for item in csv.DictReader(handle)}
        missing = sorted(MANDATORY_CHECKS - checks.keys())
        failed = sorted(
            name for name in MANDATORY_CHECKS
            if checks.get(name) != "pass"
            and not (name in NOT_APPLICABLE_CHECKS and checks.get(name) == "not_applicable")
        )
        if missing:
            reasons.append("missing mandatory checks: " + ", ".join(missing))
        if failed:
            reasons.append("failed mandatory checks: " + ", ".join(failed))
        audit_status = "pass" if not missing and not failed else "fail"

    status = "valid" if not reasons else "needs_review"
    extra: tuple[Path, ...] = ()
    return ReportManifest(
        date_key=date_key,
        controlled_window=row.get("controlled_window", f"{date_key} 00:00-24:00 HKT"),
        reference_window=row.get("reference_window", "not_available"),
        energy_basis=row.get("basis", ""),
        baseline_kwh=_number(row, "baseline_kwh"),
        current_kwh=_number(row, "current_kwh"),
        saving_kwh=_number(row, "saving_kwh"),
        saving_pct=_number(row, "saving_pct"),
        measured_baseline_kwh=_number(row, "measured_baseline_kwh"),
        measured_current_kwh=_number(row, "measured_current_kwh"),
        measured_saving_kwh=_number(row, "measured_saving_kwh"),
        measured_saving_pct=_number(row, "measured_saving_pct"),
        measured_energy_status=row.get("measured_energy_status", "unavailable"),
        completeness_ratio=_number(row, "completeness_ratio") or 0.0,
        self_check_status=audit_status,
        status=status,
        status_reason="; ".join(reasons),
        daily_report_path=report_path if report_path.is_file() else None,
        power_report_path=power_report_path if power_report_path.is_file() else None,
        workbook_path=workbook_path if workbook_path.is_file() else None,
        summary_csv_path=summary_path if summary_path.is_file() else None,
        self_check_audit_path=audit_path if audit_path.is_file() else None,
        additional_artifacts=extra,
        actual_water_temperature_strategy=row.get("actual_water_temperature_strategy", "not_available"),
        baseline_initial_tier=row.get("baseline_initial_tier", "not_available"),
        baseline_plan_issue_time_hkt=row.get("baseline_plan_issue_time_hkt", "not_available"),
    )
