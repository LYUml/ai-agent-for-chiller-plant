from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CalculatedChwr:
    value_c: Optional[float]
    quality: str
    guest_return_c: Optional[float]
    hotel_return_c: Optional[float]


def _finite(value: object) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def calculate_independent_chwr(
    *,
    guest_flow: object,
    guest_supply_c: object,
    guest_delta_t_c: object,
    hotel_flow: object,
    hotel_supply_c: object,
    hotel_delta_t_c: object,
) -> CalculatedChwr:
    """Calculate a Guest/Hotel-only flow-weighted CHWR proxy."""
    guest_flow_value = _finite(guest_flow)
    guest_supply = _finite(guest_supply_c)
    guest_delta = _finite(guest_delta_t_c)
    hotel_flow_value = _finite(hotel_flow)
    hotel_supply = _finite(hotel_supply_c)
    hotel_delta = _finite(hotel_delta_t_c)

    guest_return = (
        guest_supply + abs(guest_delta)
        if guest_supply is not None and guest_delta is not None
        else None
    )
    hotel_return = (
        hotel_supply + abs(hotel_delta)
        if hotel_supply is not None and hotel_delta is not None
        else None
    )
    guest_valid = (
        guest_flow_value is not None
        and guest_flow_value > 0
        and guest_return is not None
    )
    hotel_valid = (
        hotel_flow_value is not None
        and hotel_flow_value > 0
        and hotel_return is not None
    )

    if guest_valid and hotel_valid:
        total_flow = guest_flow_value + hotel_flow_value
        value = (
            guest_flow_value * guest_return + hotel_flow_value * hotel_return
        ) / total_flow
        return CalculatedChwr(value, "good", guest_return, hotel_return)
    if guest_valid:
        return CalculatedChwr(
            guest_return, "degraded_guest_only", guest_return, hotel_return
        )
    if hotel_valid:
        return CalculatedChwr(
            hotel_return, "degraded_hotel_only", guest_return, hotel_return
        )
    return CalculatedChwr(None, "unavailable", guest_return, hotel_return)
