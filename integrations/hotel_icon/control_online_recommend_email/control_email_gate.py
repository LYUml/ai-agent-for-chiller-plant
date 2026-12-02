from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


CHILLER_ORDER = ("WCC1", "WCC2", "WCC3", "WCC4")


def default_send_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_control_signature": None,
        "last_control_email_sent_at": None,
        "active_failure_signature": None,
        "active_failure_notified_at": None,
    }


def build_control_signature(payload: dict[str, Any]) -> dict[str, Any]:
    raw_units = payload.get("recommended_on")
    raw_temp = payload.get("recommended_chws_sp_c")
    if not isinstance(raw_units, list) or raw_temp is None:
        raise ValueError("latest recommendation is missing control signature fields")

    raw_unit_names = {str(unit) for unit in raw_units}
    units = [unit for unit in CHILLER_ORDER if unit in raw_unit_names]
    if not units:
        raise ValueError("recommended_on contains no recognized chiller")

    try:
        temperature = round(float(raw_temp), 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("recommended_chws_sp_c is not numeric") from exc

    signature = {
        "recommended_on": units,
        "recommended_chws_sp_c": temperature,
    }
    if bool((payload.get("terminal_comfort") or {}).get("both_cold")):
        signature["terminal_both_cold"] = True
    manual_mode = ((payload.get("terminal_comfort") or {}).get("manual_small_mode") or {})
    if manual_mode.get("manual_review_required"):
        signature["manual_small_mode_status"] = str(manual_mode.get("status") or "unknown")
    return signature


def build_failure_signature(payload: dict[str, Any]) -> dict[str, str]:
    risk_level = str(payload.get("risk_level") or "").strip()
    risk_reason = str(payload.get("risk_reason") or "").strip()
    if not risk_level or not risk_reason:
        raise ValueError("failure payload is missing risk classification")
    return {"risk_level": risk_level, "risk_reason": risk_reason}


def load_send_state(path: Path) -> tuple[dict[str, Any], str | None]:
    if not path.exists():
        return default_send_state(), None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("notification state must be a JSON object")
        state = default_send_state()
        state.update(payload)
        return state, None
    except (OSError, ValueError, TypeError) as exc:
        return default_send_state(), f"notification state ignored: {exc}"


def save_send_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def _comparable_control_signature(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    return {
        "recommended_on": value.get("recommended_on"),
        "recommended_chws_sp_c": value.get("recommended_chws_sp_c"),
        "terminal_both_cold": bool(value.get("terminal_both_cold", False)),
        "manual_small_mode_status": value.get("manual_small_mode_status"),
    }


def control_email_decision(
    state: dict[str, Any],
    signature: dict[str, Any],
) -> str:
    previous = state.get("last_control_signature")
    if previous is None:
        if signature.get("terminal_both_cold") or signature.get("manual_small_mode_status"):
            return "control_signature_changed"
        return "initialize_without_email"
    if _comparable_control_signature(previous) == _comparable_control_signature(signature):
        return "control_signature_unchanged"
    return "control_signature_changed"


def failure_email_decision(
    state: dict[str, Any],
    signature: dict[str, str],
) -> str:
    if state.get("active_failure_signature") == signature:
        return "failure_incident_already_notified"
    return "new_failure_incident"


def mark_control_email_sent(
    state: dict[str, Any],
    signature: dict[str, Any],
    timestamp: str,
) -> dict[str, Any]:
    updated = dict(state)
    updated["last_control_signature"] = signature
    updated["last_control_email_sent_at"] = timestamp
    updated["active_failure_signature"] = None
    updated["active_failure_notified_at"] = None
    return updated


def initialize_control_signature(
    state: dict[str, Any],
    signature: dict[str, Any],
) -> dict[str, Any]:
    updated = dict(state)
    updated["last_control_signature"] = signature
    updated["active_failure_signature"] = None
    updated["active_failure_notified_at"] = None
    return updated


def mark_failure_email_sent(
    state: dict[str, Any],
    signature: dict[str, str],
    timestamp: str,
) -> dict[str, Any]:
    updated = dict(state)
    updated["active_failure_signature"] = signature
    updated["active_failure_notified_at"] = timestamp
    return updated


def clear_failure_incident(state: dict[str, Any]) -> dict[str, Any]:
    updated = dict(state)
    updated["active_failure_signature"] = None
    updated["active_failure_notified_at"] = None
    return updated
