from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ReportManifest:
    date_key: str
    controlled_window: str
    reference_window: str
    energy_basis: str
    baseline_kwh: float | None
    current_kwh: float | None
    saving_kwh: float | None
    saving_pct: float | None
    measured_baseline_kwh: float | None
    measured_current_kwh: float | None
    measured_saving_kwh: float | None
    measured_saving_pct: float | None
    measured_energy_status: str
    completeness_ratio: float
    self_check_status: str
    status: str
    status_reason: str
    daily_report_path: Path | None
    summary_csv_path: Path | None
    self_check_audit_path: Path | None
    power_report_path: Path | None = None
    workbook_path: Path | None = None
    additional_artifacts: tuple[Path, ...] = field(default_factory=tuple)
    actual_water_temperature_strategy: str = "not_available"
    baseline_initial_tier: str = "not_available"
    baseline_plan_issue_time_hkt: str = "not_available"

    def __post_init__(self) -> None:
        if self.status not in {"valid", "needs_review"}:
            raise ValueError(f"unsupported report status: {self.status}")
        if not 0.0 <= float(self.completeness_ratio) <= 1.0:
            raise ValueError("completeness_ratio must be between 0 and 1")
        if self.status != "valid":
            return
        if self.self_check_status != "pass":
            raise ValueError("valid report requires passing self checks")
        if not self.energy_basis:
            raise ValueError("valid report requires an energy basis")
        for field_name in ("baseline_kwh", "current_kwh", "saving_kwh", "saving_pct"):
            if getattr(self, field_name) is None:
                raise ValueError(f"valid report requires {field_name}")
        for path in self.required_artifacts:
            if not path.is_file():
                raise ValueError(f"missing required artifact: {path}")

    @property
    def required_artifacts(self) -> tuple[Path, ...]:
        values = (
            self.daily_report_path,
            self.power_report_path,
            self.workbook_path,
            self.summary_csv_path,
            self.self_check_audit_path,
        )
        return tuple(Path(value).expanduser().resolve() for value in values if value is not None)

    @property
    def all_artifacts(self) -> tuple[Path, ...]:
        return self.required_artifacts + tuple(
            Path(value).expanduser().resolve() for value in self.additional_artifacts
        )
