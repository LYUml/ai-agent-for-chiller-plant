from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NightPressure:
    active: bool
    reasons: tuple[str, ...]
    threshold_c: float


def hold_remaining_s(now_ts: int, transition_ts: int, hold_s: int) -> int:
    if transition_ts < 0:
        return 0
    elapsed_s = max(0, int(now_ts) - int(transition_ts))
    return max(0, int(hold_s) - elapsed_s)


def advance_confirmation(votes: int, active: bool, required: int) -> tuple[int, bool]:
    if not active:
        return 0, False
    required_votes = max(1, int(required))
    next_votes = min(required_votes, max(0, int(votes)) + 1)
    return next_votes, next_votes >= required_votes


def night_lower_pressure(
    weather_mode: str,
    chwr_c: float | None,
    chwr_delta_c: float | None,
    hot_threshold_c: float,
    cool_threshold_c: float,
    rapid_rise_c: float,
) -> NightPressure:
    threshold_c = hot_threshold_c if weather_mode == "hot" else cool_threshold_c
    if weather_mode not in {"hot", "cool"} or chwr_c is None:
        return NightPressure(False, (), float(threshold_c))

    reasons: list[str] = []
    if float(chwr_c) >= float(threshold_c):
        reasons.append("chwr_threshold")
    if chwr_delta_c is not None and float(chwr_delta_c) > float(rapid_rise_c):
        reasons.append("rapid_rise")
    return NightPressure(bool(reasons), tuple(reasons), float(threshold_c))
