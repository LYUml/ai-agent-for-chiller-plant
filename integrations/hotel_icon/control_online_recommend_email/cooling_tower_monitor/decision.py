"""Pure one-step cooling-tower advice; this module never commands equipment.

Low-temperature decisions use open-tower return water. High-temperature
decisions use estimated supply water.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from math import isfinite

from .snapshot import CoolingTowerObservation, TowerSnapshot

LOW_ENTRY_C = 25.0
LOW_RELEASE_C = 26.0
HIGH_ENTRY_C = 29.0
HIGH_RELEASE_C = 28.0
CONFIRMATIONS = 2
REMINDER_MINUTES = 30
HKT = timezone(timedelta(hours=8))


@dataclass
class MonitorState:
    low_votes: int = 0
    high_votes: int = 0
    release_votes: int = 0
    active_direction: str | None = None
    pending_action_signature: str | None = None
    pending_since_hkt: str | None = None
    reminder_sent: bool = False
    last_sent_signature: str | None = None
    pending_target_tower: str | None = None
    pending_target_state: str | None = None
    pending_kind: str | None = None
    status_fault_signature: str | None = None
    status_fault_since_hkt: str | None = None
    status_fault_reminder_sent: bool = False
    last_status_email_signature: str | None = None
    return_unavailable_notified: bool = False


@dataclass(frozen=True)
class Advice:
    kind: str
    target_tower: str | None = None
    target_state: str | None = None
    action_signature: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class StatusAlert:
    kind: str
    signature: str | None = None
    issues: tuple[tuple[str, tuple[str, ...]], ...] = ()
    reason: str = ""


def _valid_temperature(value: float | None) -> bool:
    return value is not None and isfinite(value) and 5.0 <= value <= 50.0


def _time(value: datetime | str) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed.replace(tzinfo=HKT) if parsed.tzinfo is None else parsed.astimezone(HKT)


def _normalize_issues(issues) -> tuple[tuple[str, tuple[str, ...]], ...]:
    normalized = tuple(
        sorted(
            (str(tower), tuple(sorted(str(point) for point in points)))
            for tower, points in issues
        )
    )
    if any(tower not in ("CT1", "CT2", "CT3", "CT4") or not points
           for tower, points in normalized):
        raise ValueError("Invalid cooling-tower fan-status issue")
    return normalized


def _status_signature(issues: tuple[tuple[str, tuple[str, ...]], ...]) -> str:
    return json.dumps(issues, ensure_ascii=True, separators=(",", ":"))


def _status_issues(signature: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    try:
        payload = json.loads(signature)
        return _normalize_issues(payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise ValueError("Invalid cooling-tower fan-status signature") from None


def evaluate_status_alert(
    state: MonitorState,
    issues,
    now_hkt: datetime | str,
) -> tuple[MonitorState, StatusAlert]:
    """Evaluate open-tower fan feedback independently from temperature advice."""
    new = replace(state)
    normalized = _normalize_issues(issues)
    now = _time(now_hkt)
    if normalized:
        signature = _status_signature(normalized)
        if signature != new.status_fault_signature:
            new.status_fault_signature = signature
            new.status_fault_since_hkt = now.isoformat()
            new.status_fault_reminder_sent = False
            return new, StatusAlert(
                "fan_status_fault", signature, normalized,
                "Open-tower fan status is missing or conflicting.",
            )
        since = _time(new.status_fault_since_hkt) if new.status_fault_since_hkt else now
        if (not new.status_fault_reminder_sent
                and now - since >= timedelta(minutes=REMINDER_MINUTES)):
            new.status_fault_reminder_sent = True
            return new, StatusAlert(
                "remind_fan_status_fault", signature, normalized,
                "Open-tower fan status fault remains after 30 minutes.",
            )
        return new, StatusAlert(
            "hold_status_fault", signature, normalized,
            "Open-tower fan status fault is unchanged.",
        )
    if new.status_fault_signature:
        signature = new.status_fault_signature
        previous = _status_issues(signature)
        new.status_fault_signature = None
        new.status_fault_since_hkt = None
        new.status_fault_reminder_sent = False
        return new, StatusAlert(
            "fan_status_recovery", signature, previous,
            "Previously reported fan status fault has cleared.",
        )
    return new, StatusAlert("hold_status_ok", reason="No open-tower fan status fault.")


def _clear_pending(state: MonitorState) -> None:
    state.pending_action_signature = None
    state.pending_since_hkt = None
    state.pending_target_tower = None
    state.pending_target_state = None
    state.pending_kind = None
    state.reminder_sent = False


def _acknowledged(state: MonitorState, obs: CoolingTowerObservation) -> bool:
    tower = obs.towers.get(state.pending_target_tower)
    if tower is None or not tower.fan_status_complete:
        return False
    target = state.pending_target_state
    if state.pending_kind == "open_extra_tower":
        if tower.tower_id == "CT4":
            return tower.water_path_open and target == "low" and tower.ct4_mode == "low"
        return tower.water_path_open and tower.fan_count == 1
    if target in ("low", "high"):
        return tower.ct4_mode == target
    return ((target == "one_fan" and tower.fan_count == 1)
            or (target == "two_fans" and tower.fan_count == 2))


def _available_for_extra(tower: TowerSnapshot | None) -> bool:
    """An add-tower action requires a verified stopped, isolated auto tower."""
    return bool(tower is not None and not tower.water_path_open
                and tower.valve_pair_closed and tower.fault == 0 and tower.auto == 1
                and tower.fan_status_complete
                and (tower.ct4_mode == "off" if tower.tower_id == "CT4" else tower.fan_count == 0))


def _select(obs: CoolingTowerObservation, direction: str) -> tuple[str, TowerSnapshot | None, str | None]:
    opened = [tower for tower in obs.towers.values() if tower.water_path_open]
    reducing = direction == "low"
    fan_count = 2 if reducing else 1
    candidates = [tower for tower in opened
                  if tower.tower_id in ("CT1", "CT2", "CT3")
                  and tower.fan_status_complete and tower.fan_count == fan_count]
    def rank(tower: TowerSnapshot) -> tuple[float, str]:
        value = tower.swt_c
        score = (value if reducing else -value) if _valid_temperature(value) else float("inf")
        return score, tower.tower_id
    if candidates:
        return ("recommend_reduce" if reducing else "recommend_increase",
                min(candidates, key=rank), "one_fan" if reducing else "two_fans")
    ct4 = obs.towers.get("CT4")
    if ct4 and ct4.water_path_open and ct4.ct4_mode == ("high" if reducing else "low"):
        return ("recommend_reduce" if reducing else "recommend_increase",
                ct4, "low" if reducing else "high")
    if reducing:
        verified_running = sum(
            tower.fan_count for tower in opened if tower.fan_status_complete
        )
        return ("retain_last_fan" if verified_running == 1 else "hold"), None, None
    # Unknown/off modes do not count as maximum capacity. Adding another tower
    # is permitted only after every open tower has reached its maximum step.
    all_maxed = bool(opened) and all(
        (tower.fan_status_complete and tower.ct4_mode == "high")
        if tower.tower_id == "CT4"
        else (tower.fan_status_complete and tower.fan_count == 2)
        for tower in opened
    )
    if all_maxed:
        available = [tower for tower in obs.towers.values() if _available_for_extra(tower)]
        if available:
            target = min(available, key=lambda tower: tower.tower_id)
            return "open_extra_tower", target, "low" if target.tower_id == "CT4" else "one_fan"
    return "hold", None, None


def evaluate(
    state: MonitorState,
    observation: CoolingTowerObservation,
    approach_c: float | None = None,
    now_hkt: datetime | str | None = None,
) -> tuple[MonitorState, Advice]:
    """Return copied state and advice without mutating either input.

    Non-actionable data pauses the state machine, including reminder/recovery
    processing. A reminder is emitted once after 30 minutes; execution is never
    assumed. ``approach_c`` is accepted solely for caller diagnostic compatibility.
    """
    new = replace(state)
    temp = observation.estimated_cw_supply_temp_c
    supply_valid = observation.actionable and _valid_temperature(temp)
    return_temp = observation.open_return_temp_c
    missing_ct1_return = observation.open_tower_ids == ("CT1",) and return_temp is None
    if not missing_ct1_return:
        new.return_unavailable_notified = False
    if not supply_valid and return_temp is None and not missing_ct1_return:
        return new, Advice("data_unavailable", reason="Supply and open-tower return temperatures unavailable.")
    now = _time(now_hkt if now_hkt is not None else observation.observed_at_hkt)

    if new.pending_action_signature:
        # Exact field execution wins first. Otherwise an unsafe extra-tower
        # target pauses the entire state machine, including recovery votes.
        if _acknowledged(new, observation):
            _clear_pending(new)
            new.low_votes = new.high_votes = new.release_votes = 0
            return new, Advice("field_change_observed", reason="Advised target observed in field state.")
        if (new.pending_kind == "open_extra_tower"
                and not _available_for_extra(observation.towers.get(new.pending_target_tower))):
            return new, Advice("data_unavailable", reason="Pending extra tower is no longer safely available.")

    if new.active_direction:
        released = ((new.active_direction == "low" and return_temp is not None
                     and return_temp >= LOW_RELEASE_C)
                    or (new.active_direction == "high" and supply_valid and temp <= HIGH_RELEASE_C))
        new.release_votes = new.release_votes + 1 if released else 0
        if new.release_votes >= CONFIRMATIONS:
            direction = new.active_direction
            _clear_pending(new)
            new.active_direction = None
            new.low_votes = new.high_votes = new.release_votes = 0
            new.last_sent_signature = f"recovery:{direction}"
            return new, Advice("recovery", action_signature=new.last_sent_signature,
                               reason=("Two consecutive return-temperature recovery observations."
                                       if direction == "low" else
                                       "Two consecutive supply-temperature recovery observations."))

    # Votes track every actionable sample, even while the pending-action lock
    # prevents selecting a new target. Observed acknowledgement resets them.
    direction, votes = None, 0
    if return_temp is not None and return_temp < LOW_ENTRY_C and not (supply_valid and temp >= HIGH_ENTRY_C):
        new.low_votes = min(new.low_votes + 1, CONFIRMATIONS)
        new.high_votes = 0
        direction, votes = "low", new.low_votes
    elif supply_valid and temp >= HIGH_ENTRY_C:
        new.high_votes = min(new.high_votes + 1, CONFIRMATIONS)
        new.low_votes = 0
        direction, votes = "high", new.high_votes
    else:
        new.low_votes = new.high_votes = 0

    # A confirmed high supply temperature supersedes an older low return
    # event, even if the return probe is now unavailable.
    if direction == "high" and votes >= CONFIRMATIONS and new.active_direction == "low":
        _clear_pending(new)
        new.active_direction = None
        new.release_votes = 0

    if missing_ct1_return and not new.return_unavailable_notified and (
        votes < CONFIRMATIONS or new.pending_action_signature
    ):
        new.return_unavailable_notified = True
        return new, Advice("return_unavailable", action_signature="ct1:return_unavailable")

    if new.pending_action_signature:
        kind = "hold_pending_action"
        if (not new.reminder_sent and new.pending_since_hkt is not None
                and (new.active_direction != "low" or direction == "low")
                and now - _time(new.pending_since_hkt) >= timedelta(minutes=REMINDER_MINUTES)):
            new.reminder_sent = True
            kind = "remind_same_action"
        return new, Advice(kind, new.pending_target_tower, new.pending_target_state,
                           new.pending_action_signature, "Awaiting observed field execution.")

    if direction is None:
        return new, Advice("hold", reason="No qualifying low return or high supply temperature.")

    # Finish recovery of an existing event before starting the opposite event.
    if new.active_direction is not None and new.active_direction != direction:
        return new, Advice("hold", reason="Awaiting confirmed recovery of active event.")
    if votes < CONFIRMATIONS:
        return new, Advice("confirm_reduce" if direction == "low" else "confirm_increase",
                           reason=f"Awaiting second consecutive qualifying {'return' if direction == 'low' else 'supply'} temperature.")

    new.active_direction = direction
    kind, tower, target = _select(observation, direction)
    signature = f"{direction}:{kind}:{tower.tower_id if tower else '-'}:{target or '-'}"
    if kind == "hold" or (kind == "retain_last_fan" and new.last_sent_signature == signature):
        return new, Advice("hold", reason="No further safe fan/speed step available.")
    new.last_sent_signature = signature
    if kind == "retain_last_fan":
        return new, Advice(kind, action_signature=signature,
                           reason="Retain final running fan; never stop the last fan.")
    new.pending_action_signature = signature
    new.pending_since_hkt = now.isoformat()
    new.pending_target_tower = tower.tower_id
    new.pending_target_state = target
    new.pending_kind = kind
    new.reminder_sent = False
    return new, Advice(kind, tower.tower_id, target, signature,
                       "Two qualifying observations; recommend exactly one fan/speed/tower step.")
