from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import re
from typing import Callable, Mapping
from zoneinfo import ZoneInfo

from chiller_staging_strategy import CapacityTier
from core.types import Commands, Sensors
from supervisor import Supervisor, SupervisorState

from .store import CapacityShadowStore
from .types import DailyCapacityRecord


HKT = ZoneInfo("Asia/Hong_Kong")
TIER_WEIGHT = {
    CapacityTier.ONE_LARGE.value: 1,
    CapacityTier.LARGE_SMALL.value: 2,
    CapacityTier.TWO_LARGE.value: 3,
}


def _current_units(sensors: Sensors) -> set[str]:
    return {unit for unit, value in sensors.chiller_on.items() if int(value) == 1}


def _target_units(sensors: Sensors, command: Commands) -> set[str]:
    return (_current_units(sensors) - set(command.chiller_stop)) | set(command.chiller_start)


def _tier_for_units(units: set[str]) -> str:
    large_count = sum(unit != "WCC4" for unit in units)
    small_count = int("WCC4" in units)
    if large_count == 1 and small_count == 0:
        return CapacityTier.ONE_LARGE.value
    if large_count == 1 and small_count == 1:
        return CapacityTier.LARGE_SMALL.value
    if large_count == 2 and small_count == 0:
        return CapacityTier.TWO_LARGE.value
    return "unknown"


def _direction(current_tier: str, target_tier: str) -> str:
    current_weight = TIER_WEIGHT.get(current_tier)
    target_weight = TIER_WEIGHT.get(target_tier)
    if current_weight is None or target_weight is None:
        return "unknown"
    if target_weight > current_weight:
        return "up"
    if target_weight < current_weight:
        return "down"
    return "hold"


def _timing_classification(fixed: Mapping[str, object], shadow: Mapping[str, object]) -> str:
    fixed_direction = str(fixed.get("timing_direction", "unknown"))
    shadow_direction = str(shadow.get("timing_direction", "unknown"))
    fixed_target = TIER_WEIGHT.get(str(fixed.get("target_tier", "unknown")))
    shadow_target = TIER_WEIGHT.get(str(shadow.get("target_tier", "unknown")))
    if fixed_target is None or shadow_target is None:
        return "unknown"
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


def _utilization(load_kw: float | None, capacity_kw: float | None) -> float | None:
    if load_kw is None or capacity_kw is None or capacity_kw <= 0:
        return None
    return float(load_kw) / float(capacity_kw)


def _capacity_for_tier(tier: str, one_large: float, large_small: float) -> float | None:
    if tier == CapacityTier.ONE_LARGE.value:
        return one_large
    if tier == CapacityTier.LARGE_SMALL.value:
        return large_small
    if tier == CapacityTier.TWO_LARGE.value:
        return 2.0 * one_large
    return None


def _decision_summary(
    *,
    sensors: Sensors,
    command: Commands,
    state: SupervisorState | None,
    one_large_capacity_kw: float,
    large_small_capacity_kw: float,
) -> dict[str, object]:
    current_tier = _tier_for_units(_current_units(sensors))
    target_tier = _tier_for_units(_target_units(sensors, command))
    capacity = _capacity_for_tier(
        current_tier,
        one_large_capacity_kw,
        large_small_capacity_kw,
    )
    intent_utilization = None
    for note in command.notes:
        match = re.search(r"\butil=([0-9]+(?:\.[0-9]+)?)", str(note))
        if str(note).startswith("ChillerIntent:") and match:
            intent_utilization = float(match.group(1))
            break
    capacity_screen_notes = [
        str(note)
        for note in command.notes
        if str(note).startswith("CHWSSP:")
        and ("capacity" in str(note).lower() or "util" in str(note).lower())
    ]
    return {
        "current_tier": current_tier,
        "target_tier": target_tier,
        "current_load_utilization": (
            intent_utilization
            if intent_utilization is not None
            else _utilization(sensors.load_kw, capacity)
        ),
        "timing_direction": _direction(current_tier, target_tier),
        "chws_sp_c": command.chws_sp_c,
        "chwst_capacity_screen_outcome": (
            getattr(state, "last_chws_sp_action", None)
            if state is not None
            else (capacity_screen_notes[-1] if capacity_screen_notes else None)
        ),
        "chwst_window_reason": (
            getattr(state, "chwst_window_reason", None) if state is not None else None
        ),
        "chiller_start": list(command.chiller_start),
        "chiller_stop": list(command.chiller_stop),
    }


def compare_shadow_capacity_decision(
    *,
    supervisor: Supervisor,
    state: SupervisorState,
    sensors: Sensors,
    live_command: Commands,
    daily_record: DailyCapacityRecord,
    dt_s: int = 900,
) -> dict[str, object]:
    """Simulate the daily capacities on owned clones only.

    The returned mapping contains plain JSON values and can never be used as a
    live command object.
    """

    sensor_date = datetime.fromtimestamp(int(sensors.ts), tz=HKT).date().isoformat()
    if daily_record.effective_date_hkt != sensor_date:
        raise ValueError(
            "daily capacity record is not effective for the sensor HKT date: "
            f"{daily_record.effective_date_hkt} != {sensor_date}"
        )
    if daily_record.control_applied:
        raise ValueError("capacity shadow record must have control_applied=false")

    fixed_supervisor = deepcopy(supervisor)
    fixed_state = deepcopy(state)
    fixed_sensors = deepcopy(sensors)
    fixed_command = fixed_supervisor.step(fixed_sensors, fixed_state, dt_s=dt_s)

    shadow_supervisor = deepcopy(supervisor)
    shadow_state = deepcopy(state)
    shadow_sensors = deepcopy(sensors)

    large = float(daily_record.large_capacity_kw)
    small = float(daily_record.small_capacity_kw)
    large_small = large + small
    for unit in tuple(shadow_supervisor.chiller_seq.cfg.cap_kw):
        shadow_supervisor.chiller_seq.cfg.cap_kw[unit] = small if unit == "WCC4" else large
    # The production classifier uses a kW threshold; keep physical unit types
    # stable even when a valid daily large estimate is below the fixed 2000 kW threshold.
    shadow_supervisor.chiller_seq.cfg.large_unit_capacity_threshold_kw = (large + small) / 2.0
    shadow_supervisor.chiller_seq.cfg.single_large_effective_capacity_kw = large
    shadow_supervisor.chiller_seq.cfg.large_small_effective_capacity_kw = large_small
    shadow_supervisor.chiller_seq.cfg.large_small_soft_capacity_kw = large_small
    shadow_supervisor.tier_policy_cfg = replace(
        shadow_supervisor.tier_policy_cfg,
        one_large_capacity_kw=large,
        large_small_capacity_kw=large_small,
        large_small_soft_capacity_kw=large_small,
    )

    shadow_command = shadow_supervisor.step(shadow_sensors, shadow_state, dt_s=dt_s)
    fixed_one_large = float(supervisor.tier_policy_cfg.one_large_capacity_kw)
    fixed_large_small = float(supervisor.tier_policy_cfg.large_small_capacity_kw)
    fixed_small = float(supervisor.chiller_seq.cfg.cap_kw.get("WCC4", 0.0))
    comparison_at = datetime.fromtimestamp(int(sensors.ts), tz=HKT).isoformat()
    fixed_summary = _decision_summary(
        sensors=fixed_sensors,
        command=fixed_command,
        state=fixed_state,
        one_large_capacity_kw=fixed_one_large,
        large_small_capacity_kw=fixed_large_small,
    )
    shadow_summary = _decision_summary(
        sensors=shadow_sensors,
        command=shadow_command,
        state=shadow_state,
        one_large_capacity_kw=large,
        large_small_capacity_kw=large_small,
    )
    return {
        "status": "compared",
        "comparison_at_hkt": comparison_at,
        "effective_date_hkt": daily_record.effective_date_hkt,
        "daily_status": daily_record.status,
        "daily_confidence": daily_record.confidence,
        "control_applied": False,
        "one_large_capacity_kw": large,
        "large_small_capacity_kw": large_small,
        "two_large_capacity_kw": 2.0 * large,
        "fixed_capacities": {
            "one_large_capacity_kw": fixed_one_large,
            "small_unit_capacity_kw": fixed_small,
            "large_small_capacity_kw": fixed_large_small,
            "two_large_capacity_kw": 2.0 * fixed_one_large,
        },
        "shadow_capacities": {
            "one_large_capacity_kw": large,
            "small_unit_capacity_kw": small,
            "large_small_capacity_kw": large_small,
            "two_large_capacity_kw": 2.0 * large,
        },
        "fixed_matches_live_command": fixed_command == live_command,
        "fixed": fixed_summary,
        "shadow": shadow_summary,
        "tier_target_differs": fixed_summary["target_tier"] != shadow_summary["target_tier"],
        "chwst_capacity_screen_differs": (
            fixed_summary["chwst_capacity_screen_outcome"]
            != shadow_summary["chwst_capacity_screen_outcome"]
        ),
        "timing_classification": _timing_classification(fixed_summary, shadow_summary),
    }


def record_shadow_capacity_comparison_nonfatal(
    *,
    supervisor: Supervisor,
    state: SupervisorState,
    sensors: Sensors,
    live_command: Commands,
    store: CapacityShadowStore,
    record_loader: Callable[[], DailyCapacityRecord | None] | None = None,
    dt_s: int = 900,
) -> Mapping[str, object] | None:
    """Append comparison evidence without allowing shadow errors to escape."""

    try:
        daily_record = (record_loader or store.load_latest_valid)()
        if daily_record is None:
            store.append_comparison({
                "status": "comparison_skipped",
                "comparison_at_hkt": datetime.fromtimestamp(int(sensors.ts), tz=HKT).isoformat(),
                "reason": "daily_record_unavailable",
                "control_applied": False,
            })
            return None
        payload = compare_shadow_capacity_decision(
            supervisor=supervisor,
            state=state,
            sensors=sensors,
            live_command=live_command,
            daily_record=daily_record,
            dt_s=dt_s,
        )
        store.append_comparison(payload)
        return payload
    except Exception as error:
        try:
            store.append_comparison({
                "status": "comparison_failed",
                "comparison_at_hkt": datetime.fromtimestamp(int(sensors.ts), tz=HKT).isoformat(),
                "error_type": type(error).__name__,
                "error": str(error)[:1000],
                "control_applied": False,
            })
        except Exception:
            pass
        return None
