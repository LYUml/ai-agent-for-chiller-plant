from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd


GROUPS = {"A": (1, 2, 3, 4), "B": (5, 6)}
MIN_RUNTIME_GAP_H = 300.0
MIN_ROTATION_GAP_DAYS = 14.0
OTHER_GROUP_HOLD_H = 24.0
MAX_SAFE_LOAD_KW = 2800.0
MAX_ACCUMULATION_INTERVAL_H = 2.0
HK_TZ = ZoneInfo("Asia/Hong_Kong")


@dataclass
class CwpRotationState:
    runtime_hours: dict[int, float] = field(
        default_factory=lambda: {idx: 0.0 for idx in range(1, 7)}
    )
    last_accumulation_utc: str | None = None
    last_rotation_utc: dict[str, str | None] = field(
        default_factory=lambda: {"A": None, "B": None}
    )
    outstanding: dict[str, Any] | None = None
    last_recommended_group: str | None = None
    last_recommended_group_utc: str | None = None
    initialized: bool = False


def _utc(value: Any) -> pd.Timestamp | None:
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    return None if pd.isna(ts) else pd.Timestamp(ts)


def _normalized_state(state: CwpRotationState) -> CwpRotationState:
    normalized = copy.deepcopy(state)
    normalized.runtime_hours = {
        idx: float(normalized.runtime_hours.get(idx, normalized.runtime_hours.get(str(idx), 0.0)))
        for idx in range(1, 7)
    }
    normalized.last_rotation_utc = {
        group: normalized.last_rotation_utc.get(group) for group in GROUPS
    }
    return normalized


def load_state(path: str | Path) -> CwpRotationState:
    state_path = Path(path)
    if not state_path.exists():
        return CwpRotationState()
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        payload["runtime_hours"] = {
            int(key): float(value)
            for key, value in (payload.get("runtime_hours") or {}).items()
        }
        return _normalized_state(CwpRotationState(**payload))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return CwpRotationState()


def save_state(path: str | Path, state: CwpRotationState) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(asdict(_normalized_state(state)), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    temp_path.replace(state_path)


def accumulate_runtime(
    state: CwpRotationState,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
) -> CwpRotationState:
    updated = _normalized_state(state)
    now = _utc(now_utc)
    previous = _utc(updated.last_accumulation_utc)
    if now is None:
        return updated
    if previous is not None:
        elapsed_h = (now - previous).total_seconds() / 3600.0
        if 0.0 < elapsed_h <= MAX_ACCUMULATION_INTERVAL_H:
            for idx in range(1, 7):
                if pump_on.get(idx) == 1:
                    updated.runtime_hours[idx] += elapsed_h
    updated.last_accumulation_utc = now.isoformat()
    return updated


def _history_status(row: pd.Series, idx: int) -> int | None:
    for name in (f"B4F-CWP{idx}-RNS", f"CWP{idx}_on"):
        value = row.get(name)
        if value is None or pd.isna(value):
            continue
        try:
            parsed = int(float(value))
        except (TypeError, ValueError):
            continue
        if parsed in (0, 1):
            return parsed
    return None


def initialize_from_history(history: pd.DataFrame) -> CwpRotationState:
    state = CwpRotationState()
    time_column = next(
        (name for name in ("datetime_utc", "_time", "timestamp") if name in history.columns),
        None,
    )
    if history.empty or time_column is None:
        return state
    work = history.copy()
    work["_advisor_time"] = pd.to_datetime(work[time_column], utc=True, errors="coerce")
    work = work.dropna(subset=["_advisor_time"]).sort_values("_advisor_time")
    if work.empty:
        return state
    rows = list(work.iterrows())
    for position, (_, row) in enumerate(rows[:-1]):
        timestamp = pd.Timestamp(row["_advisor_time"])
        next_timestamp = pd.Timestamp(rows[position + 1][1]["_advisor_time"])
        elapsed_h = (next_timestamp - timestamp).total_seconds() / 3600.0
        if 0.0 < elapsed_h <= MAX_ACCUMULATION_INTERVAL_H:
            for idx in range(1, 7):
                if _history_status(row, idx) == 1:
                    state.runtime_hours[idx] += elapsed_h
    state.last_accumulation_utc = pd.Timestamp(work.iloc[-1]["_advisor_time"]).isoformat()
    state.initialized = True
    return state


def reconcile_outstanding_rotation(
    state: CwpRotationState,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
    pump_available: dict[int, int],
    required_counts: dict[str, int],
) -> CwpRotationState:
    updated = _normalized_state(state)
    outstanding = updated.outstanding or {}
    group = outstanding.get("group")
    if group not in GROUPS:
        return updated
    try:
        from_idx = int(str(outstanding["from_pump"]).replace("CWP", ""))
        to_idx = int(str(outstanding["to_pump"]).replace("CWP", ""))
    except (KeyError, ValueError):
        updated.outstanding = None
        return updated
    if pump_available.get(to_idx) != 1:
        updated.outstanding = None
        return updated
    states = [pump_on.get(idx) for idx in GROUPS[group]]
    required = int(required_counts.get(group, 0))
    if (
        required > 0
        and all(value in (0, 1) for value in states)
        and pump_on.get(from_idx) == 0
        and pump_on.get(to_idx) == 1
        and sum(int(value) for value in states) == required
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
    required_counts: dict[str, int],
    state: CwpRotationState,
    now: pd.Timestamp,
) -> dict[str, Any] | None:
    indices = GROUPS[group]
    required = int(required_counts.get(group, 0))
    states = [pump_on.get(idx) for idx in indices]
    if required <= 0 or any(value not in (0, 1) for value in states):
        return None
    running = [idx for idx in indices if pump_on.get(idx) == 1]
    if len(running) != required:
        return None
    stopped = [
        idx for idx in indices
        if pump_on.get(idx) == 0 and pump_available.get(idx) == 1
    ]
    if not stopped:
        return None
    from_idx = max(running, key=lambda idx: (state.runtime_hours[idx], -idx))
    to_idx = min(stopped, key=lambda idx: (state.runtime_hours[idx], idx))
    difference_h = state.runtime_hours[from_idx] - state.runtime_hours[to_idx]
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
        "from_pump": f"CWP{from_idx}",
        "to_pump": f"CWP{to_idx}",
        "from_runtime_h": round(state.runtime_hours[from_idx], 3),
        "to_runtime_h": round(state.runtime_hours[to_idx], 3),
        "runtime_difference_h": round(difference_h, 3),
        "required_running_count": required,
        "days_since_rotation": round(days_since_rotation, 3) if days_since_rotation is not None else None,
        "manual_only": True,
        "command_published": False,
    }


def evaluate_rotation(
    *,
    now_utc: pd.Timestamp,
    pump_on: dict[int, int | None],
    pump_available: dict[int, int],
    required_counts: dict[str, int],
    current_load_kw: float | None,
    forecast_2h_peak_kw: float | None,
    chwr_change_1h_c: float | None,
    chiller_transition_active: bool,
    state: CwpRotationState,
) -> tuple[dict[str, Any] | None, CwpRotationState]:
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
        candidate for group in GROUPS
        if (candidate := _candidate_for_group(
            group, pump_on, pump_available, required_counts, updated, now
        )) is not None
    ]
    if not candidates:
        return None, updated
    last_recommended_at = _utc(updated.last_recommended_group_utc)
    if last_recommended_at is not None:
        elapsed_h = (now - last_recommended_at).total_seconds() / 3600.0
        if 0.0 <= elapsed_h < OTHER_GROUP_HOLD_H:
            candidates = [c for c in candidates if c["group"] == updated.last_recommended_group]
            if not candidates:
                return None, updated
    candidates.sort(key=lambda item: (-float(item["runtime_difference_h"]), item["group"]))
    selected = candidates[0]
    key = (selected["group"], selected["from_pump"], selected["to_pump"])
    outstanding = updated.outstanding or {}
    old_key = (outstanding.get("group"), outstanding.get("from_pump"), outstanding.get("to_pump"))
    updated.outstanding = {
        "group": selected["group"],
        "from_pump": selected["from_pump"],
        "to_pump": selected["to_pump"],
        "required_running_count": selected["required_running_count"],
    }
    if key != old_key:
        updated.last_recommended_group = selected["group"]
        updated.last_recommended_group_utc = now.isoformat()
    return selected, updated
