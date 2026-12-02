from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


PERMANENTLY_HIDDEN_ACTUAL_UNITS = frozenset()


def display_actual_on_map(state_map: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a display-only copy with explicitly hidden units forced off.

    The caller's raw state is deliberately left untouched so fault handling and
    stop sequencing can still see a physically open hidden unit.
    """
    displayed = dict(state_map or {})
    for unit in PERMANENTLY_HIDDEN_ACTUAL_UNITS:
        if unit in displayed:
            displayed[unit] = 0
    return displayed


def display_actual_units(values: Any) -> list[str]:
    """Normalize a legacy actual-unit value and remove explicitly hidden units."""
    if isinstance(values, Mapping):
        units = []
        for name, state in values.items():
            try:
                is_on = int(state) == 1
            except (TypeError, ValueError):
                is_on = False
            if is_on:
                units.append(str(name))
    elif isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
        units = [str(name) for name in values]
    elif isinstance(values, str):
        units = [part.strip() for part in values.split(",") if part.strip()]
    else:
        units = []
    return [unit for unit in units if unit not in PERMANENTLY_HIDDEN_ACTUAL_UNITS]
