from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd


GROUPS = {"A": (1, 2, 3), "B": (4, 5, 6)}
MIN_RUNTIME_GAP_H = 600.0
MIN_ROTATION_GAP_DAYS = 14.0
OTHER_GROUP_HOLD_H = 24.0
MAX_SAFE_LOAD_KW = 2800.0
MAX_ACCUMULATION_INTERVAL_H = 2.0
HK_TZ = ZoneInfo("Asia/Hong_Kong")


@dataclass
class PumpRotationState:
    runtime_hours: dict[int, float] = field(
        default_factory=lambda: {idx: 0.0 for idx in range(1, 7)}
    )
    last_accumulation_utc: str | None = None
    last_rotation_utc: dict[str, str | None] = field(
        default_factory=lambda: {"A": None, "B": None}
    )
    outstanding: dict[str, Any] | None = None
    last_highlight_date_hkt: str | None = None
    last_recommended_group: str | None = None
    last_recommended_group_utc: str | None = None
    initialized: bool = False


def _utc(value: Any) -> pd.Timestamp | None:
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(ts):
        return None
    return pd.Timestamp(ts)


def _normalized_state(state: PumpRotationState) -> PumpRotationState:
    normalized = copy.deepcopy(state)
    normalized.runtime_hours = {
        idx: float(normalized.runtime_hours.get(idx, normalized.runtime_hours.get(str(idx), 0.0)))
        for idx in range(1, 7)
    }
    normalized.last_rotation_utc = {
        group: normalized.last_rotation_utc.get(group)
        for group in GROUPS
    }
    return normalized


def load_state(path: str | Path) -> PumpRotationState:
    state_path = Path(path)
    if not state_path.exists():
        return PumpRotationState()
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        payload["runtime_hours"] = {
            int(key): float(value)
            for key, value in (payload.get("runtime_hours") or {}).items()
        }
        return _normalized_state(PumpRotationState(**payload))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return PumpRotationState()


def save_state(path: str | Path, state: PumpRotationState) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(asdict(_normalized_state(state)), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    temp_path.replace(state_path)


def accumulate_runtime(
    state: PumpRotationState,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
) -> PumpRotationState:
    updated = _normalized_state(state)
    now = _utc(now_utc)
    previous = _utc(updated.last_accumulation_utc)
    if now is None:
        return updated

    updated.last_accumulation_utc = now.isoformat()
    if previous is None:
        return updated

    elapsed_h = (now - previous).total_seconds() / 3600.0
    if elapsed_h <= 0.0 or elapsed_h > MAX_ACCUMULATION_INTERVAL_H:
        return updated

    for idx in range(1, 7):
        if pump_on.get(idx) == 1:
            updated.runtime_hours[idx] += elapsed_h
    return updated


def _history_time_column(history: pd.DataFrame) -> str | None:
    for name in ("datetime_utc", "_time", "time"):
        if name in history.columns:
            return name
    return None


def _history_status(row: pd.Series, idx: int) -> int | None:
    for name in (f"B4F-SCHWP{idx}-RNS", f"SCHWP{idx}_on"):
        value = row.get(name)
        if value is None or pd.isna(value):
            continue
        try:
            numeric = int(float(value))
        except (TypeError, ValueError):
            continue
        if numeric in (0, 1):
            return numeric
    return None


def initialize_from_history(history: pd.DataFrame) -> PumpRotationState:
    state = PumpRotationState()
    time_column = _history_time_column(history)
    if history.empty or time_column is None:
        return state

    work = history.copy()
    work["_advisor_time"] = pd.to_datetime(work[time_column], utc=True, errors="coerce")
    work = work.dropna(subset=["_advisor_time"]).sort_values("_advisor_time")
    if work.empty:
        return state

    previous_active: dict[str, int | None] = {"A": None, "B": None}
    rows = list(work.iterrows())
    for position, (_, row) in enumerate(rows):
        timestamp = pd.Timestamp(row["_advisor_time"])
        statuses = {idx: _history_status(row, idx) for idx in range(1, 7)}

        for group, indices in GROUPS.items():
            values = [statuses[idx] for idx in indices]
            active = [idx for idx in indices if statuses[idx] == 1]
            if all(value is not None for value in values) and len(active) == 1:
                active_idx = active[0]
                if previous_active[group] is not None and previous_active[group] != active_idx:
                    state.last_rotation_utc[group] = timestamp.isoformat()
                previous_active[group] = active_idx

        if position + 1 >= len(rows):
            continue
        next_timestamp = pd.Timestamp(rows[position + 1][1]["_advisor_time"])
        elapsed_h = (next_timestamp - timestamp).total_seconds() / 3600.0
        if elapsed_h <= 0.0 or elapsed_h > MAX_ACCUMULATION_INTERVAL_H:
            continue
        for idx, status in statuses.items():
            if status == 1:
                state.runtime_hours[idx] += elapsed_h

    state.last_accumulation_utc = pd.Timestamp(work.iloc[-1]["_advisor_time"]).isoformat()
    state.initialized = True
    return state


def confirm_completed_rotation(
    state: PumpRotationState,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
) -> PumpRotationState:
    return reconcile_outstanding_rotation(
        state,
        now_utc,
        pump_on,
        {idx: 1 for idx in range(1, 7)},
    )


def reconcile_outstanding_rotation(
    state: PumpRotationState,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
    pump_available: dict[int, int],
) -> PumpRotationState:
    updated = _normalized_state(state)
    outstanding = updated.outstanding or {}
    group = outstanding.get("group")
    if group not in GROUPS:
        return updated

    try:
        from_idx = int(str(outstanding.get("from_pump", "")).replace("SCHWP", ""))
        to_idx = int(str(outstanding.get("to_pump", "")).replace("SCHWP", ""))
    except (KeyError, ValueError):
        updated.outstanding = None
        return updated

    if pump_available.get(to_idx) != 1:
        updated.outstanding = None
        return updated

    runtime_difference_h = (
        updated.runtime_hours[from_idx] - updated.runtime_hours[to_idx]
    )
    if runtime_difference_h < MIN_RUNTIME_GAP_H:
        updated.outstanding = None
        return updated

    group_states = [pump_on.get(idx) for idx in GROUPS[group]]
    if (
        all(value in (0, 1) for value in group_states)
        and pump_on.get(from_idx) == 0
        and pump_on.get(to_idx) == 1
        and sum(int(value) for value in group_states) == 1
    ):
        now = _utc(now_utc)
        if now is not None:
            updated.last_rotation_utc[group] = now.isoformat()
            updated.outstanding = None
    return updated


def _candidate_for_group(
    group: str,
    pump_on: dict[int, int | None],
    pump_available: dict[int, int],
    state: PumpRotationState,
    now: pd.Timestamp,
) -> dict[str, Any] | None:
    indices = GROUPS[group]
    statuses = [pump_on.get(idx) for idx in indices]
    if any(value not in (0, 1) for value in statuses):
        return None
    running = [idx for idx in indices if pump_on.get(idx) == 1]
    if len(running) != 1:
        return None

    current_idx = running[0]
    off_indices = [
        idx
        for idx in indices
        if pump_on.get(idx) == 0 and pump_available.get(idx) == 1
    ]
    if not off_indices:
        return None
    candidate_idx = min(off_indices, key=lambda idx: (state.runtime_hours[idx], idx))
    difference_h = state.runtime_hours[current_idx] - state.runtime_hours[candidate_idx]
    if difference_h < MIN_RUNTIME_GAP_H:
        return None

    last_rotation = _utc(state.last_rotation_utc.get(group))
    days_since_rotation = None
    if last_rotation is not None:
        days_since_rotation = (now - last_rotation).total_seconds() / 86400.0
        if days_since_rotation < MIN_ROTATION_GAP_DAYS:
            return None

    return {
        "group": group,
        "from_pump": f"SCHWP{current_idx}",
        "to_pump": f"SCHWP{candidate_idx}",
        "from_runtime_h": round(state.runtime_hours[current_idx], 3),
        "to_runtime_h": round(state.runtime_hours[candidate_idx], 3),
        "runtime_difference_h": round(difference_h, 3),
        "days_since_rotation": (
            round(days_since_rotation, 3) if days_since_rotation is not None else None
        ),
        "manual_only": True,
        "command_published": False,
    }


def evaluate_rotation(
    *,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
    pump_available: dict[int, int],
    current_load_kw: float | None,
    forecast_2h_peak_kw: float | None,
    chwr_change_1h_c: float | None,
    chiller_transition_active: bool,
    state: PumpRotationState,
) -> tuple[dict[str, Any] | None, PumpRotationState]:
    updated = _normalized_state(state)
    now = _utc(now_utc)
    if now is None or not updated.initialized:
        return None, updated

    local_now = now.tz_convert(HK_TZ)
    if not (local_now.hour >= 22 or local_now.hour < 6):
        return None, updated
    if current_load_kw is None or float(current_load_kw) > MAX_SAFE_LOAD_KW:
        return None, updated
    if forecast_2h_peak_kw is None or float(forecast_2h_peak_kw) > MAX_SAFE_LOAD_KW:
        return None, updated
    if chwr_change_1h_c is None or float(chwr_change_1h_c) > 0.0:
        return None, updated
    if chiller_transition_active:
        return None, updated

    candidates = [
        candidate
        for group in GROUPS
        if (
            candidate := _candidate_for_group(
                group,
                pump_on,
                pump_available,
                updated,
                now,
            )
        ) is not None
    ]
    if not candidates:
        return None, updated

    last_recommended_at = _utc(updated.last_recommended_group_utc)
    if last_recommended_at is not None:
        elapsed_h = (now - last_recommended_at).total_seconds() / 3600.0
        if 0.0 <= elapsed_h < OTHER_GROUP_HOLD_H:
            candidates = [
                candidate
                for candidate in candidates
                if candidate["group"] == updated.last_recommended_group
            ]
            if not candidates:
                return None, updated

    candidates.sort(key=lambda item: (-float(item["runtime_difference_h"]), item["group"]))
    selected = candidates[0]
    key = (selected["group"], selected["from_pump"], selected["to_pump"])
    outstanding = updated.outstanding or {}
    outstanding_key = (
        outstanding.get("group"),
        outstanding.get("from_pump"),
        outstanding.get("to_pump"),
    )
    date_key = local_now.strftime("%Y-%m-%d")
    same_advice = key == outstanding_key
    selected["highlight_today"] = not (
        same_advice and updated.last_highlight_date_hkt == date_key
    )

    updated.outstanding = {
        "group": selected["group"],
        "from_pump": selected["from_pump"],
        "to_pump": selected["to_pump"],
    }
    if selected["highlight_today"]:
        updated.last_highlight_date_hkt = date_key
    if not same_advice:
        updated.last_recommended_group = selected["group"]
        updated.last_recommended_group_utc = now.isoformat()
    return selected, updated
