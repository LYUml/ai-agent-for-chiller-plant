from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


PRESSURE_CONFIRMATIONS = 2
RELEASE_CONFIRMATIONS = 2
SWT_PRESSURE_C = 29.0
APPROACH_PRESSURE_C = 4.0
RWT_RISE_PRESSURE_C = 0.5
SWT_RELEASE_C = 27.5
APPROACH_RELEASE_C = 3.0
MAX_CT_COUNT = 4


@dataclass
class CtExtraAdvisorState:
    pressure_votes: int = 0
    release_votes: int = 0
    active_target_ct_count: int | None = None
    active_pressure_reasons: list[str] = field(default_factory=list)


def load_state(path: str | Path) -> CtExtraAdvisorState:
    state_path = Path(path)
    if not state_path.exists():
        return CtExtraAdvisorState()
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        return CtExtraAdvisorState(
            pressure_votes=max(0, int(payload.get("pressure_votes", 0))),
            release_votes=max(0, int(payload.get("release_votes", 0))),
            active_target_ct_count=(
                int(payload["active_target_ct_count"])
                if payload.get("active_target_ct_count") is not None
                else None
            ),
            active_pressure_reasons=[
                str(value) for value in payload.get("active_pressure_reasons", [])
            ],
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return CtExtraAdvisorState()


def save_state(path: str | Path, state: CtExtraAdvisorState) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(asdict(state), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temp_path.replace(state_path)


def _status(
    state: CtExtraAdvisorState,
    *,
    status: str,
    reason: str,
    effective_chiller_count: int,
    current_ct_count: int,
    target_ct_count: int | None,
    mean_swt_c: float | None,
    outdoor_wet_bulb_c: float | None,
    approach_c: float | None,
    rwt_change_1h_c: float | None,
    pressure_reasons: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "effective_chiller_count": effective_chiller_count,
        "current_ct_count": current_ct_count,
        "target_ct_count": target_ct_count,
        "mean_swt_c": mean_swt_c,
        "outdoor_wet_bulb_c": outdoor_wet_bulb_c,
        "approach_c": approach_c,
        "rwt_change_1h_c": rwt_change_1h_c,
        "pressure_reasons": list(pressure_reasons or []),
        "pressure_votes": state.pressure_votes,
        "release_votes": state.release_votes,
        "command_published": False,
    }


def _advice(
    *,
    effective_chiller_count: int,
    current_ct_count: int,
    target_ct_count: int,
    mean_swt_c: float | None,
    outdoor_wet_bulb_c: float | None,
    approach_c: float | None,
    rwt_change_1h_c: float | None,
    pressure_reasons: list[str],
) -> dict[str, Any]:
    labels = {
        "swt_high": "SWT达到阈值",
        "approach_high": "Approach达到阈值",
        "rwt_rising_fast": "RWT一小时上升达到阈值",
    }
    return {
        "effective_chiller_count": effective_chiller_count,
        "current_ct_count": current_ct_count,
        "recommended_ct_count": target_ct_count,
        "mean_swt_c": mean_swt_c,
        "outdoor_wet_bulb_c": outdoor_wet_bulb_c,
        "approach_c": approach_c,
        "rwt_change_1h_c": rwt_change_1h_c,
        "pressure_reasons": pressure_reasons,
        "reason_labels": [labels[reason] for reason in pressure_reasons],
        "command_published": False,
    }


def evaluate_extra_ct(
    state: CtExtraAdvisorState,
    *,
    effective_chiller_count: int,
    current_ct_count: int,
    available_extra_ct_count: int,
    mean_swt_c: float | None,
    outdoor_wet_bulb_c: float | None,
    rwt_change_1h_c: float | None,
    chiller_transition_active: bool,
) -> tuple[CtExtraAdvisorState, dict[str, Any] | None, dict[str, Any]]:
    updated = copy.deepcopy(state)
    effective_chiller_count = max(0, int(effective_chiller_count))
    current_ct_count = max(0, int(current_ct_count))
    available_extra_ct_count = max(0, int(available_extra_ct_count))
    target = min(MAX_CT_COUNT, effective_chiller_count + 1)
    approach_c = (
        float(mean_swt_c) - float(outdoor_wet_bulb_c)
        if mean_swt_c is not None and outdoor_wet_bulb_c is not None
        else None
    )

    def result(status: str, reason: str, advice=None, reasons=None):
        return updated, advice, _status(
            updated,
            status=status,
            reason=reason,
            effective_chiller_count=effective_chiller_count,
            current_ct_count=current_ct_count,
            target_ct_count=target if effective_chiller_count else None,
            mean_swt_c=mean_swt_c,
            outdoor_wet_bulb_c=outdoor_wet_bulb_c,
            approach_c=approach_c,
            rwt_change_1h_c=rwt_change_1h_c,
            pressure_reasons=reasons,
        )

    if effective_chiller_count <= 0:
        updated.pressure_votes = 0
        updated.release_votes = 0
        updated.active_target_ct_count = None
        updated.active_pressure_reasons = []
        return result("inactive", "no_effective_running_chiller")

    if current_ct_count >= target:
        updated.pressure_votes = 0
        updated.release_votes = 0
        updated.active_target_ct_count = None
        updated.active_pressure_reasons = []
        return result("satisfied", "extra_ct_already_running")

    if updated.active_target_ct_count is not None:
        released = (
            mean_swt_c is not None
            and approach_c is not None
            and float(mean_swt_c) <= SWT_RELEASE_C
            and approach_c <= APPROACH_RELEASE_C
        )
        updated.release_votes = updated.release_votes + 1 if released else 0
        if updated.release_votes >= RELEASE_CONFIRMATIONS:
            updated.pressure_votes = 0
            updated.release_votes = 0
            updated.active_target_ct_count = None
            updated.active_pressure_reasons = []
            return result("inactive", "thermal_pressure_released")

        active_target = min(target, int(updated.active_target_ct_count))
        active_advice = _advice(
            effective_chiller_count=effective_chiller_count,
            current_ct_count=current_ct_count,
            target_ct_count=active_target,
            mean_swt_c=float(mean_swt_c) if mean_swt_c is not None else None,
            outdoor_wet_bulb_c=(
                float(outdoor_wet_bulb_c) if outdoor_wet_bulb_c is not None else None
            ),
            approach_c=float(approach_c) if approach_c is not None else None,
            rwt_change_1h_c=rwt_change_1h_c,
            pressure_reasons=list(updated.active_pressure_reasons),
        )
        return result("recommend_extra_ct", "active_advice_held", active_advice)

    if chiller_transition_active:
        updated.pressure_votes = 0
        updated.release_votes = 0
        return result("blocked", "chiller_transition_active")

    if current_ct_count < effective_chiller_count:
        updated.pressure_votes = 0
        return result("blocked", "base_ct_count_not_met")

    if target <= current_ct_count or available_extra_ct_count <= 0:
        updated.pressure_votes = 0
        return result("blocked", "no_available_extra_ct")

    if mean_swt_c is None or outdoor_wet_bulb_c is None or approach_c is None:
        updated.pressure_votes = 0
        return result("blocked", "temperature_data_incomplete")

    pressure_reasons: list[str] = []
    if float(mean_swt_c) >= SWT_PRESSURE_C:
        pressure_reasons.append("swt_high")
    if approach_c >= APPROACH_PRESSURE_C:
        pressure_reasons.append("approach_high")
    if rwt_change_1h_c is not None and float(rwt_change_1h_c) > RWT_RISE_PRESSURE_C:
        pressure_reasons.append("rwt_rising_fast")

    if not pressure_reasons:
        updated.pressure_votes = 0
        return result("inactive", "thermal_pressure_not_met")

    updated.pressure_votes += 1
    if updated.pressure_votes < PRESSURE_CONFIRMATIONS:
        return result("confirming", "thermal_pressure_needs_confirmation", reasons=pressure_reasons)

    updated.active_target_ct_count = target
    updated.active_pressure_reasons = list(pressure_reasons)
    updated.release_votes = 0
    advice = _advice(
        effective_chiller_count=effective_chiller_count,
        current_ct_count=current_ct_count,
        target_ct_count=target,
        mean_swt_c=float(mean_swt_c),
        outdoor_wet_bulb_c=float(outdoor_wet_bulb_c),
        approach_c=float(approach_c),
        rwt_change_1h_c=rwt_change_1h_c,
        pressure_reasons=pressure_reasons,
    )
    return result("recommend_extra_ct", "thermal_pressure_confirmed", advice, pressure_reasons)
