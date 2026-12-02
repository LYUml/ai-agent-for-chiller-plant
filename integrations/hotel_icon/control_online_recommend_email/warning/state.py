from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import pandas as pd


def load_warning_state(path: str | Path) -> Dict[str, Any]:
    state_path = Path(path)
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_warning_state(path: str | Path, state: Dict[str, Any]) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def update_warning_state(
    *,
    previous_state: Dict[str, Any],
    active_events: Iterable[Dict[str, Any]],
    now_utc: Any,
    repeat_interval_minutes: int = 60,
    send_recovery: bool = True,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    now = pd.Timestamp(now_utc)
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    now = now.tz_convert("UTC")
    now_text = now.isoformat()

    previous_warnings = dict((previous_state or {}).get("warnings", {}))
    next_warnings: Dict[str, Any] = dict(previous_warnings)
    notifiable: List[Dict[str, Any]] = []
    active_by_key = {_warning_key(event): dict(event) for event in active_events}

    for key, event in active_by_key.items():
        existing = previous_warnings.get(key, {})
        first_triggered = existing.get("first_triggered_utc") or now_text
        should_notify = (
            existing.get("status") != "active"
            or _minutes_since(existing.get("last_notified_utc"), now) >= repeat_interval_minutes
        )

        event_with_status = dict(event)
        event_with_status["status"] = "active"
        if should_notify:
            notifiable.append(event_with_status)

        next_warnings[key] = {
            "status": "active",
            "first_triggered_utc": first_triggered,
            "last_seen_utc": now_text,
            "last_notified_utc": now_text if should_notify else existing.get("last_notified_utc"),
            "event": event,
        }

    for key, existing in previous_warnings.items():
        if key in active_by_key or existing.get("status") != "active":
            continue
        event = dict(existing.get("event", {}))
        event["status"] = "resolved"
        if send_recovery:
            notifiable.append(event)
        next_warnings[key] = {
            **existing,
            "status": "resolved",
            "resolved_utc": now_text,
            "last_notified_utc": now_text if send_recovery else existing.get("last_notified_utc"),
        }

    return {"warnings": next_warnings}, notifiable


def _warning_key(event: Dict[str, Any]) -> str:
    detail = event.get("point") or event.get("target_equipment") or event.get("name") or "site"
    return f"{event.get('rule_id', 'unknown')}:{detail}"


def _minutes_since(timestamp_text: Any, now: pd.Timestamp) -> float:
    if not timestamp_text:
        return float("inf")
    timestamp = pd.to_datetime(timestamp_text, utc=True, errors="coerce")
    if pd.isna(timestamp):
        return float("inf")
    return float((now - timestamp).total_seconds() / 60.0)
