"""Normalize field points without issuing equipment commands.

The supply temperature is an estimate from open tower water paths, rather
than a measured common-header temperature. Unknown inputs remain unknown.
"""

from dataclasses import dataclass
from statistics import fmean
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class TowerSnapshot:
    tower_id: str
    water_path_open: bool
    fan_count: int
    ct4_mode: str
    swt_c: float | None
    fault: int | None
    auto: int | None
    # False also covers unknown/mismatched pairs; never infer availability from
    # water_path_open=False alone.
    valve_pair_closed: bool = False
    # Legacy explicit snapshots remain compatible; the field normalizer below
    # always derives completeness from both raw status points.
    fan_status_complete: bool = True
    rwt_c: float | None = None


@dataclass(frozen=True)
class CoolingTowerObservation:
    observed_at_hkt: str
    towers: Mapping[str, TowerSnapshot]
    open_tower_ids: tuple[str, ...]
    estimated_cw_supply_temp_c: float | None
    actionable: bool
    open_fan_status_issues: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def __post_init__(self) -> None:
        # Copy first so callers cannot mutate the snapshot through their input.
        object.__setattr__(self, "towers", MappingProxyType(dict(self.towers)))

    @property
    def open_return_temp_c(self) -> float | None:
        readings = [tower.rwt_c for tower in self.towers.values()
                    if tower.water_path_open and tower.rwt_c is not None]
        return fmean(readings) if readings else None

    @property
    def other_return_temperatures(self) -> dict[str, float]:
        if self.open_tower_ids != ("CT1",) or self.open_return_temp_c is not None:
            return {}
        return {key: tower.rwt_c for key, tower in self.towers.items()
                if key != "CT1" and tower.rwt_c is not None}


def _binary(value: Any) -> int | None:
    """Return a normalized binary status, preserving unknown values."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int(number) if number in (0.0, 1.0) else None


def _temperature(value: Any) -> float | None:
    """Accept plausible tower water temperatures, including both limits."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 5.0 <= number <= 50.0 else None


def build_observation(
    observed_at_hkt: str, row: Mapping[str, Any]
) -> CoolingTowerObservation:
    """Build a pure field snapshot; participation requires both valve statuses."""
    towers: dict[str, TowerSnapshot] = {}
    open_fan_status_issues: list[tuple[str, tuple[str, ...]]] = []
    for number in range(1, 5):
        tower_id = f"CT{number}"
        prefix = f"RF-{tower_id}"
        water_path_open = (
            _binary(row.get(f"{prefix}-RWVLVS")) == 1
            and _binary(row.get(f"{prefix}-SWVLVS")) == 1
        )
        ct4_mode = "n.a."
        if number == 4:
            high = _binary(row.get(f"{prefix}-HSPDS"))
            low = _binary(row.get(f"{prefix}-LSPDS"))
            ct4_mode = {(1, 0): "high", (0, 1): "low", (0, 0): "off"}.get(
                (high, low), "invalid"
            )
            fan_count = int(ct4_mode in ("high", "low"))
            fan_status_complete = ct4_mode != "invalid"
            issue_points = tuple(
                point for point, value in (
                    (f"{prefix}-HSPDS", high),
                    (f"{prefix}-LSPDS", low),
                ) if value is None
            )
            if not issue_points and high == low == 1:
                issue_points = (f"{prefix}-HSPDS", f"{prefix}-LSPDS")
        else:
            status_points = tuple(f"{prefix}-F{fan}S" for fan in (1, 2))
            statuses = [_binary(row.get(point)) for point in status_points]
            fan_count = sum(status == 1 for status in statuses)
            fan_status_complete = all(status is not None for status in statuses)
            issue_points = tuple(
                point for point, status in zip(status_points, statuses)
                if status is None
            )
        towers[tower_id] = TowerSnapshot(
            tower_id=tower_id,
            water_path_open=water_path_open,
            fan_count=fan_count,
            ct4_mode=ct4_mode,
            swt_c=_temperature(row.get(f"{prefix}-SWT")),
            fault=_binary(row.get(f"{prefix}-CE")),
            auto=_binary(row.get(f"{prefix}-AMS")),
            valve_pair_closed=(
                _binary(row.get(f"{prefix}-RWVLVS")) == 0
                and _binary(row.get(f"{prefix}-SWVLVS")) == 0
            ),
            fan_status_complete=fan_status_complete,
            rwt_c=_temperature(row.get(f"{prefix}-RWT")),
        )
        if water_path_open and issue_points:
            open_fan_status_issues.append((tower_id, issue_points))

    open_tower_ids = tuple(t.tower_id for t in towers.values() if t.water_path_open)
    temperatures = [
        towers[tower_id].swt_c
        for tower_id in open_tower_ids
        if towers[tower_id].swt_c is not None
    ]
    estimated_swt = fmean(temperatures) if temperatures else None
    return CoolingTowerObservation(
        observed_at_hkt=observed_at_hkt,
        towers=towers,
        open_tower_ids=open_tower_ids,
        estimated_cw_supply_temp_c=estimated_swt,
        actionable=estimated_swt is not None,
        open_fan_status_issues=tuple(open_fan_status_issues),
    )
