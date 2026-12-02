from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from warning_engine.models import WarningEvent


def load_state(path: str | Path) -> dict[str, Any]:
    state_path = Path(path)
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_state(path: str | Path, state: dict[str, Any]) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def update_state(
    previous_state: dict[str, Any],
    active_events: list[WarningEvent],
    *,
    now_utc: Any,
    repeat_interval_minutes: int,
    record_notification: bool = True,
    max_notifications_per_incident: int | None = None,
) -> tuple[dict[str, Any], list[WarningEvent]]:
    """更新告警状态；每次持续异常独立计数，只累计已确认发送成功的通知。"""

    if max_notifications_per_incident is not None and max_notifications_per_incident < 1:
        raise ValueError("max_notifications_per_incident must be >= 1 or None")

    now = pd.Timestamp(now_utc)
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    now = now.tz_convert("UTC")
    now_text = now.isoformat()

    previous_warnings = dict((previous_state or {}).get("warnings", {}))
    next_warnings = dict(previous_warnings)
    notifiable: list[WarningEvent] = []
    active_by_key = {_event_key(event): event for event in active_events}

    for key, event in active_by_key.items():
        existing = previous_warnings.get(key, {})
        was_active = existing.get("status") == "active"
        # 恢复后再触发属于新一轮异常，次数和通知时间均不能沿用上一轮。
        first_triggered = (existing.get("first_triggered_utc") or now_text) if was_active else now_text
        last_notified = existing.get("last_notified_utc") if was_active else None
        # 旧状态没有次数时，有发送时间只能证明至少发过一次，不能反推历史总数。
        notification_count = int(existing.get("notification_count", 1 if last_notified else 0)) if was_active else 0
        below_limit = max_notifications_per_incident is None or notification_count < max_notifications_per_incident
        should_notify = below_limit and (
            not was_active
            or _minutes_since(last_notified, now) >= repeat_interval_minutes
        )
        if should_notify:
            notifiable.append(event)
        next_warnings[key] = {
            "status": "active",
            "first_triggered_utc": first_triggered,
            "last_seen_utc": now_text,
            # 如果 SMTP 发送失败，不能当成已经通知过；否则下一轮会被去重吃掉。
            "last_notified_utc": now_text if should_notify and record_notification else last_notified,
            "notification_count": notification_count + int(should_notify and record_notification),
            "event": event.__dict__,
        }

    for key, existing in previous_warnings.items():
        if key in active_by_key or existing.get("status") != "active":
            continue
        next_warnings[key] = {**existing, "status": "resolved", "resolved_utc": now_text}

    return {"warnings": next_warnings}, notifiable


def _event_key(event: WarningEvent) -> str:
    detail = event.canonical_point or event.point or event.name
    return f"{event.rule_id}:{detail}"


def _minutes_since(timestamp_text: Any, now: pd.Timestamp) -> float:
    if not timestamp_text:
        return float("inf")
    timestamp = pd.to_datetime(timestamp_text, utc=True, errors="coerce")
    if pd.isna(timestamp):
        return float("inf")
    return float((now - timestamp).total_seconds() / 60.0)
