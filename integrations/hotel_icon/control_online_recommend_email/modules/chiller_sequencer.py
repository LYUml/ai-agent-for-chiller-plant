from __future__ import annotations

import itertools
import math
from datetime import datetime
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from core.types import Sensors


# -------------------------
# State / Config / Outputs
# -------------------------
@dataclass
class ChillerState:
    runtime_s: Dict[str, int] = field(default_factory=dict)
    last_on_ts: Dict[str, int] = field(default_factory=dict)
    last_off_ts: Dict[str, int] = field(default_factory=dict)
    lead_chiller: Optional[str] = None

    # for trend gating (tightness)
    last_chwr_c: Optional[float] = None
    last_ts: Optional[int] = None
    last_chwr_quality: str = "unavailable"


@dataclass
class ChillerSequencerConfig:
    chillers: List[str]
    cap_kw: Dict[str, float]
    permanently_disabled_chillers: List[str] = field(default_factory=list)

    # anti short-cycling
    min_on_s: int = 20 * 60
    min_off_s: int = 20 * 60

    # staging hysteresis on utilization
    up_th: float = 0.95
    down_th: float = 0.55
    stage_down_max_chwr_c: float = 12.0
    stage_up_direct_util: float = 1.0
    stage_up_direct_kw_deadband: float = 100.0
    stage_up_return_water_c: float = 13.0
    comfort_chwr_c: float = 13.5
    stage_up_min_chws_sp_c: float = 7.0
    comfort_stage_up_observe_s: int = 3600

    min_on_units: int = 1
    max_on_units: int = 4

    # capacity reserve (absolute kW)
    reserve_kw: float = 0.0
    large_unit_capacity_threshold_kw: float = 2000.0
    single_large_effective_capacity_kw: Optional[float] = None
    large_small_effective_capacity_kw: Optional[float] = None
    stage_down_margin_ratio: float = 0.85
    long_forecast_horizon_s: int = 2 * 3600
    night_stage_down_enabled: bool = True
    night_stage_down_start_hour: int = 0
    night_stage_down_end_hour: int = 6
    night_stage_down_max_chwr_c: float = 14.0
    night_stage_down_max_chwr_slope_c_per_h: float = 0.30
    night_stage_down_max_load_kw: Optional[float] = None
    morning_stage_up_enabled: bool = True
    morning_stage_up_start_hour: int = 6
    morning_stage_up_end_hour: int = 10
    daytime_large_small_preference_enabled: bool = True
    daytime_large_small_start_hour: int = 10
    daytime_large_small_end_hour: int = 18
    large_small_soft_capacity_kw: float = 3000.0
    large_small_soft_chwr_max_c: float = 13.0

    # ---------- multi-step prediction usage ----------
    default_pred_dt_s: int = 15 * 60
    startup_s: int = 20 * 60
    buffer_s: int = 10 * 60
    plan_horizon_s: int = 60 * 60

    # persistence filter: require top-M within window
    persist_m: int = 2
    persist_window_s: Optional[int] = None   # None -> startup_s + buffer_s

    # ---------- tightness gating ----------
    valve_hi: float = 0.95

    # 0.0002 °C/s ≈ 0.72 °C/hour
    chwr_slope_up_c_per_s: float = 0.0002
    chwr_slope_down_c_per_s: float = -0.0002
    require_tight_for_stage_up: bool = True
    block_stage_down_when_chwr_rising: bool = True
    chwr_slope_block_stage_down_c_per_s: float = 0.0002

    # ---------- selection/scoring ----------
    plr_min: float = 0.25
    plr_max: float = 1.05
    best_plr: float = 0.85

    start_penalty: float = 10.0
    stop_penalty: float = 2.0
    w_decay: float = 0.9

    # ---------- same-capacity rotation ----------
    same_capacity_rotation_enabled: bool = True
    same_capacity_rotation_min_gap_s: int = 400 * 3600
    same_capacity_rotation_bonus: float = 4.0
    same_capacity_rotation_start_penalty: float = 2.0
    same_capacity_rotation_stop_penalty: float = 1.0
    same_capacity_rotation_runtime_weight: float = 1.0 / 3600.0
    weekly_lead_rotation_enabled: bool = True
    weekly_lead_chillers: List[str] = field(default_factory=list)
    weekly_lead_timezone: str = "Asia/Hong_Kong"

    # ---------- online safety ----------
    # If True, hold the current combo whenever target stage count is unchanged.
    # If False, allow same-count combo switching (e.g. large <-> small).
    keep_current_when_stage_count_unchanged: bool = True


@dataclass
class ChillerIntent:
    n_target: int
    reason: str
    utilization: float
    active_capacity_kw: float
    tight: bool
    l_ref_kw: float


@dataclass
class ChillerProposal:
    start: List[str] = field(default_factory=list)
    stop: List[str] = field(default_factory=list)


@dataclass
class ChillerOutput:
    intent: ChillerIntent
    proposal: ChillerProposal


def _get(d: Dict[str, int], k: str, default: int) -> int:
    return d[k] if k in d else default


# -------------------------
# Sequencer
# -------------------------
class ChillerSequencer:
    def __init__(self, cfg: ChillerSequencerConfig):
        self.cfg = cfg

    # ---------- basic status helpers ----------
    def is_permanently_disabled(self, c: str) -> bool:
        return c in self.cfg.permanently_disabled_chillers

    def is_available_for_control(self, s: Sensors, c: str) -> bool:
        if self.is_permanently_disabled(c):
            return False

        # faulted -> not available
        if _get(s.chiller_fault, c, 0) != 0:
            return False

        # optional availability signal from online layer
        avail_map = getattr(s, "chiller_available", None)
        if isinstance(avail_map, dict) and len(avail_map) > 0:
            return _get(avail_map, c, 1) == 1

        return True

    def running_units(self, s: Sensors) -> List[str]:
        # Explicitly disabled units do not contribute to running count,
        # capacity, or transition commands.
        return [
            c for c in self.cfg.chillers
            if not self.is_permanently_disabled(c)
            and _get(s.chiller_on, c, 0) == 1
        ]

    def startable_units(self, s: Sensors) -> List[str]:
        return [
            c for c in self.cfg.chillers
            if _get(s.chiller_on, c, 0) == 0 and self.is_available_for_control(s, c)
        ]

    # ---------- multi-step helpers ----------
    def _get_pred_series(self, s: Sensors) -> Tuple[List[float], int]:
        """
        Return (pred_seq, dt_pred_s).
        Fallback to single step if sequence missing.
        """
        seq = getattr(s, "load_pred_seq_kw", None)
        dt = getattr(s, "load_pred_dt_s", None)

        if seq is not None and len(seq) > 0:
            dt_s = int(dt) if dt is not None else self.cfg.default_pred_dt_s
            return [float(x) for x in seq], dt_s

        val = s.load_pred_kw if s.load_pred_kw is not None else (s.load_kw or 0.0)
        return [float(val)], self.cfg.default_pred_dt_s

    def _get_long_pred_series(self, s: Sensors) -> Tuple[List[float], int]:
        seq = getattr(s, "load_pred_24h_seq_kw", None)
        dt = getattr(s, "load_pred_24h_dt_s", None)
        if seq is not None and len(seq) > 0:
            dt_s = int(dt) if dt is not None else self.cfg.default_pred_dt_s
            return [float(x) for x in seq], dt_s
        return self._get_pred_series(s)

    def _forecast_peak(self, pred_seq: List[float], dt_pred_s: int, horizon_s: int) -> float:
        if not pred_seq:
            return 0.0
        k = max(1, min(len(pred_seq), math.ceil(horizon_s / max(dt_pred_s, 1))))
        return max(pred_seq[:k])

    def _ref_load_persistence(self, pred_seq: List[float], dt_pred_s: int, window_s: int, m: int) -> float:
        """
        Persistence-filtered reference load:
          - Consider first K points within window_s
          - Take top-m values and return their minimum
        """
        if not pred_seq:
            return 0.0

        k = max(1, min(len(pred_seq), math.ceil(window_s / max(dt_pred_s, 1))))
        window = pred_seq[:k]

        if m <= 1 or len(window) == 1:
            return max(window)

        m_eff = min(m, len(window))
        topm = sorted(window, reverse=True)[:m_eff]
        return min(topm)

    # ---------- tightness gating ----------
    def _is_tight(self, s: Sensors, st: ChillerState) -> Tuple[bool, str]:
        tight = False
        reasons = []

        if s.terminal_valve_max is not None and s.terminal_valve_max >= self.cfg.valve_hi:
            tight = True
            reasons.append("valve_high")

        if (s.chwr_c is not None) and (st.last_chwr_c is not None) and (st.last_ts is not None):
            dt = max(1, s.ts - st.last_ts)
            slope = (s.chwr_c - st.last_chwr_c) / dt

            if slope > self.cfg.chwr_slope_up_c_per_s:
                tight = True
                reasons.append("chwr_rising")

            if slope < self.cfg.chwr_slope_down_c_per_s:
                tight = False
                reasons.append("chwr_falling_override")

        return tight, ("+".join(reasons) if reasons else "no_signal")

    def _chwr_slope(self, s: Sensors, st: ChillerState) -> Optional[float]:
        if (s.chwr_c is None) or (st.last_chwr_c is None) or (st.last_ts is None):
            return None

        dt = max(1, s.ts - st.last_ts)
        return (s.chwr_c - st.last_chwr_c) / dt

    def _capacity_signature(self, units: List[str]) -> Tuple[float, ...]:
        return tuple(sorted(float(self.cfg.cap_kw.get(c, 0.0)) for c in units))

    def _is_large_unit(self, unit: str) -> bool:
        return (
            float(self.cfg.cap_kw.get(unit, 0.0))
            >= self.cfg.large_unit_capacity_threshold_kw
        )

    def _is_single_large_combo(self, units: List[str]) -> bool:
        return len(units) == 1 and self._is_large_unit(units[0])

    def _is_large_small_combo(self, units: List[str]) -> bool:
        return (
            len(units) == 2
            and sum(1 for unit in units if self._is_large_unit(unit)) == 1
        )

    def _capacity_tier_name(self, units: List[str]) -> Optional[str]:
        if self._is_single_large_combo(units):
            return "one_large"
        if self._is_large_small_combo(units):
            return "large_small"
        if len(units) == 2 and all(self._is_large_unit(unit) for unit in units):
            return "two_large"
        return None

    def _local_hour(self, ts: int) -> int:
        return datetime.fromtimestamp(
            ts,
            tz=ZoneInfo(self.cfg.weekly_lead_timezone),
        ).hour

    @staticmethod
    def _hour_in_window(hour: int, start_hour: int, end_hour: int) -> bool:
        if start_hour < end_hour:
            return start_hour <= hour < end_hour
        return hour >= start_hour or hour < end_hour

    def effective_capacity_kw(self, units: List[str] | Tuple[str, ...] | set[str]) -> float:
        unit_list = list(units)
        if not unit_list:
            return 0.0

        large_count = sum(1 for unit in unit_list if self._is_large_unit(unit))
        small_count = len(unit_list) - large_count

        if (
            len(unit_list) == 1
            and large_count == 1
            and self.cfg.single_large_effective_capacity_kw is not None
        ):
            return float(self.cfg.single_large_effective_capacity_kw)

        if (
            len(unit_list) == 2
            and large_count == 1
            and small_count == 1
            and self.cfg.large_small_effective_capacity_kw is not None
        ):
            return float(self.cfg.large_small_effective_capacity_kw)

        cap_sum = sum(float(self.cfg.cap_kw.get(unit, 0.0)) for unit in unit_list)
        return cap_sum - float(self.cfg.reserve_kw)

    def _night_stage_down_intent(
        self,
        s: Sensors,
        st: ChillerState,
        on_list: List[str],
        active_cap: float,
        utilization: float,
        tight: bool,
        control_ref: float,
    ) -> Optional[ChillerIntent]:
        if not (
            self.cfg.night_stage_down_enabled
            and self._is_large_small_combo(on_list)
            and self._hour_in_window(
                self._local_hour(s.ts),
                self.cfg.night_stage_down_start_hour,
                self.cfg.night_stage_down_end_hour,
            )
        ):
            return None

        long_seq, long_dt_s = self._get_long_pred_series(s)
        peak_2h = self._forecast_peak(long_seq, long_dt_s, self.cfg.long_forecast_horizon_s)
        current_load = float(s.load_kw or 0.0)
        night_load_cap = self.cfg.night_stage_down_max_load_kw
        if night_load_cap is not None and max(current_load, peak_2h) > float(night_load_cap):
            return ChillerIntent(
                n_target=len(on_list),
                reason=(
                    "hold(night_stage_down_load_high)"
                    f"[peak2h={peak_2h:.1f}kW,cap={float(night_load_cap):.1f}kW]"
                ),
                utilization=utilization,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        if s.chwr_c is None:
            return ChillerIntent(
                n_target=len(on_list),
                reason="hold(night_stage_down_no_chwr)",
                utilization=utilization,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        chwr_slope = self._chwr_slope(s, st)
        if chwr_slope is None:
            return ChillerIntent(
                n_target=len(on_list),
                reason="hold(night_stage_down_no_chwr_slope)",
                utilization=utilization,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        slope_c_per_h = chwr_slope * 3600.0
        predicted_chwr = float(s.chwr_c) + slope_c_per_h * (
            self.cfg.long_forecast_horizon_s / 3600.0
        )
        if (
            slope_c_per_h > self.cfg.night_stage_down_max_chwr_slope_c_per_h
            or predicted_chwr > self.cfg.night_stage_down_max_chwr_c
        ):
            return ChillerIntent(
                n_target=len(on_list),
                reason=(
                    "hold(night_stage_down_chwr_risk)"
                    f"[slope={slope_c_per_h:.2f}C/h,pred2h={predicted_chwr:.2f}C]"
                ),
                utilization=utilization,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        return ChillerIntent(
            n_target=1,
            reason=(
                "stage_down(night_low_load_24h_safe)"
                f"[peak2h={peak_2h:.1f}kW,chwr2h={predicted_chwr:.2f}C]"
            ),
            utilization=utilization,
            active_capacity_kw=active_cap,
            tight=tight,
            l_ref_kw=control_ref,
        )

    def _morning_stage_up_intent(
        self,
        s: Sensors,
        on_list: List[str],
        active_cap: float,
        utilization: float,
        tight: bool,
        control_ref: float,
    ) -> Optional[ChillerIntent]:
        if not (
            self.cfg.morning_stage_up_enabled
            and self._is_single_large_combo(on_list)
            and len(on_list) < self.cfg.max_on_units
            and self._hour_in_window(
                self._local_hour(s.ts),
                self.cfg.morning_stage_up_start_hour,
                self.cfg.morning_stage_up_end_hour,
            )
        ):
            return None

        single_large_capacity = self.effective_capacity_kw(on_list)
        long_seq, long_dt_s = self._get_long_pred_series(s)
        peak_2h = self._forecast_peak(long_seq, long_dt_s, self.cfg.long_forecast_horizon_s)
        if peak_2h <= single_large_capacity:
            return None

        return ChillerIntent(
            n_target=len(on_list) + 1,
            reason=(
                "stage_up(morning_24h_peak)"
                f"[peak2h={peak_2h:.1f}kW,cap={single_large_capacity:.1f}kW]"
            ),
            utilization=utilization,
            active_capacity_kw=active_cap,
            tight=tight,
            l_ref_kw=control_ref,
        )

    def _has_feasible_combo_for_count(
        self,
        s: Sensors,
        n_target: int,
        load_kw: float,
        margin_ratio: float = 1.0,
    ) -> bool:
        if n_target < self.cfg.min_on_units:
            return False

        running = self.running_units(s)
        startable = self.startable_units(s)
        pool = sorted(
            c for c in set(running + startable) if not self.is_permanently_disabled(c)
        )
        if n_target > len(pool):
            return False

        for subset in itertools.combinations(pool, n_target):
            effective_cap = self.effective_capacity_kw(subset)
            if effective_cap * max(margin_ratio, 1e-6) >= load_kw:
                return True
        return False

    def _daytime_large_small_preference_active(self, s: Sensors) -> bool:
        if not self.cfg.daytime_large_small_preference_enabled:
            return False
        chwr = getattr(s, "chwr_c", None)
        if chwr is None or float(chwr) >= self.cfg.large_small_soft_chwr_max_c:
            return False
        return self._hour_in_window(
            self._local_hour(s.ts),
            self.cfg.daytime_large_small_start_hour,
            self.cfg.daytime_large_small_end_hour,
        )

    def _soft_effective_capacity_kw(self, s: Sensors, units: List[str]) -> float:
        cap = self.effective_capacity_kw(units)
        if (
            self._is_large_small_combo(units)
            and s.chwr_c is not None
            and float(s.chwr_c) < self.cfg.large_small_soft_chwr_max_c
        ):
            return max(cap, float(self.cfg.large_small_soft_capacity_kw))
        if (
            self.cfg.night_stage_down_max_load_kw is not None
            and self._is_single_large_combo(units)
            and self._hour_in_window(
                self._local_hour(s.ts),
                self.cfg.night_stage_down_start_hour,
                self.cfg.night_stage_down_end_hour,
            )
        ):
            return max(cap, float(self.cfg.night_stage_down_max_load_kw))
        return cap

    def _morning_large_small_risk_active(
        self,
        s: Sensors,
        st: ChillerState,
        l_max: float,
    ) -> bool:
        if not self._hour_in_window(
            self._local_hour(s.ts),
            self.cfg.morning_stage_up_start_hour,
            self.cfg.morning_stage_up_end_hour,
        ):
            return False
        if s.chwr_c is None or st.last_chwr_c is None:
            return False
        if float(s.chwr_c) >= self.cfg.large_small_soft_chwr_max_c:
            return False
        if float(s.chwr_c) <= float(st.last_chwr_c):
            return False

        threshold = float(
            self.cfg.large_small_effective_capacity_kw
            if self.cfg.large_small_effective_capacity_kw is not None
            else self.cfg.large_small_soft_capacity_kw
        )
        return l_max >= threshold

    def _large_small_capacity_upgrade_risk_active(
        self,
        s: Sensors,
        units: List[str],
        l_max: float,
    ) -> bool:
        if not self._is_large_small_combo(units):
            return False
        current_soft_capacity = self._soft_effective_capacity_kw(s, units)
        return l_max > current_soft_capacity

    def _weekly_big_order(self, ts: int) -> List[str]:
        base = [c for c in self.cfg.weekly_lead_chillers if c in self.cfg.chillers]
        if not base:
            return []

        if not self.cfg.weekly_lead_rotation_enabled:
            return [c for c in base if not self.is_permanently_disabled(c)]

        week = datetime.fromtimestamp(
            ts,
            tz=ZoneInfo(self.cfg.weekly_lead_timezone),
        ).isocalendar().week
        shift = (week - 1) % len(base)
        rotated = base[shift:] + base[:shift]
        # Keep the historical rotation phase stable while removing disabled
        # equipment from the actual lead/selection order.
        return [c for c in rotated if not self.is_permanently_disabled(c)]

    def _weekly_big_rank_tuple(self, units: List[str], ts: int) -> Tuple[int, ...]:
        order = self._weekly_big_order(ts)
        if not order:
            return tuple()

        order_rank = {c: idx for idx, c in enumerate(order)}
        ranks = [
            order_rank[c]
            for c in units
            if c in order_rank
        ]
        return tuple(sorted(ranks))

    # ---------- decide count ----------
    def decide_count(self, s: Sensors, st: ChillerState) -> ChillerIntent:
        on_list = self.running_units(s)
        n_on = len(on_list)

        pred_seq, dt_pred_s = self._get_pred_series(s)
        window_s = (
            self.cfg.persist_window_s
            if self.cfg.persist_window_s is not None
            else (self.cfg.startup_s + self.cfg.buffer_s)
        )
        l_ref = self._ref_load_persistence(
            pred_seq,
            dt_pred_s,
            window_s=window_s,
            m=self.cfg.persist_m,
        )
        current_load = float(s.load_kw or 0.0)
        if l_ref > 1e-6 and current_load > 1e-6:
            control_ref = 0.3 * l_ref + 0.7 * current_load
        elif current_load > 1e-6:
            control_ref = current_load
        else:
            control_ref = l_ref

        tight, tight_reason = self._is_tight(s, st)

        if n_on == 0:
            return ChillerIntent(
                n_target=max(self.cfg.min_on_units, 1),
                reason=f"cold_start(ref={control_ref:.1f})",
                utilization=0.0,
                active_capacity_kw=0.0,
                tight=tight,
                l_ref_kw=control_ref,
            )

        active_cap = sum(self.cfg.cap_kw.get(c, 0.0) for c in on_list)
        effective_cap = max(self.effective_capacity_kw(on_list), 1e-6)
        util = control_ref / effective_cap
        chwr_slope = self._chwr_slope(s, st)
        chwr_rising = (
            chwr_slope is not None
            and chwr_slope > self.cfg.chwr_slope_up_c_per_s
        )
        chwr_value = float(s.chwr_c) if s.chwr_c is not None else None
        comfort_high_chwr = (
            chwr_value is not None
            and chwr_value >= self.cfg.comfort_chwr_c
        )
        chws_sp_c = getattr(s, "chws_sp_c", None)
        chws_sp_at_min = (
            chws_sp_c is not None
            and float(chws_sp_c) <= self.cfg.stage_up_min_chws_sp_c + 1e-6
        )
        last_chws_sp_action = str(getattr(s, "last_chws_sp_action", "") or "")
        last_chws_sp_change_ts = int(getattr(s, "last_chws_sp_change_ts", -1) or -1)
        comfort_lower_observed = (
            last_chws_sp_action == "lower_immediate_high_chwr"
            and last_chws_sp_change_ts >= 0
            and (int(s.ts) - last_chws_sp_change_ts) >= self.cfg.comfort_stage_up_observe_s
        )

        if (
            chwr_value is not None
            and chwr_value >= self.cfg.stage_up_return_water_c
            and n_on < self.cfg.max_on_units
            and n_on <= 1
        ):
            return ChillerIntent(
                n_target=n_on + 1,
                reason=(
                    "stage_up(return_water_over_13)"
                    f"[chwr={chwr_value:.2f}C,threshold={self.cfg.stage_up_return_water_c:.1f}C]"
                ),
                utilization=util,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        morning_stage_up_intent = self._morning_stage_up_intent(
            s=s,
            on_list=on_list,
            active_cap=active_cap,
            utilization=util,
            tight=tight,
            control_ref=control_ref,
        )
        if morning_stage_up_intent is not None:
            return morning_stage_up_intent

        if (
            self._daytime_large_small_preference_active(s)
            and self._is_single_large_combo(on_list)
            and n_on < self.cfg.max_on_units
        ):
            single_large_capacity = float(
                self.cfg.single_large_effective_capacity_kw
                if self.cfg.single_large_effective_capacity_kw is not None
                else self.effective_capacity_kw(on_list)
            )
            if control_ref > single_large_capacity:
                return ChillerIntent(
                    n_target=n_on + 1,
                    reason=(
                        "stage_up(daytime_single_large_capacity)"
                        f"[ref={control_ref:.1f}kW,cap={single_large_capacity:.1f}kW]"
                    ),
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )

        if util > self.cfg.up_th and n_on < self.cfg.max_on_units:
            overload_kw = max(0.0, control_ref - effective_cap)
            direct_capacity_overload = (
                util >= self.cfg.stage_up_direct_util
                and overload_kw >= self.cfg.stage_up_direct_kw_deadband
            )
            direct_stage_up = direct_capacity_overload or chws_sp_at_min
            if direct_stage_up:
                reason_tag = (
                    "plr_direct"
                    if direct_capacity_overload
                    else "chws_sp_at_min"
                )
                return ChillerIntent(
                    n_target=n_on + 1,
                    reason=f"stage_up({reason_tag})",
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )

            if comfort_high_chwr:
                if comfort_lower_observed:
                    return ChillerIntent(
                        n_target=n_on + 1,
                        reason="stage_up(comfort_after_1h_observation)",
                        utilization=util,
                        active_capacity_kw=active_cap,
                        tight=tight,
                        l_ref_kw=control_ref,
                    )
                return ChillerIntent(
                    n_target=n_on,
                    reason=(
                        "hold(stage_up_comfort_lower_chws_sp_first)"
                        f"[chwr={chwr_value:.2f},sp={chws_sp_c}]"
                    ),
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )

            if util >= self.cfg.stage_up_direct_util:
                return ChillerIntent(
                    n_target=n_on,
                    reason=(
                        "hold(stage_up_direct_deadband)"
                        f"[overload={overload_kw:.1f}kW < {self.cfg.stage_up_direct_kw_deadband:.1f}kW]"
                    ),
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )

            if (not self.cfg.require_tight_for_stage_up) or chwr_rising:
                slope_text = "unknown" if chwr_slope is None else f"{chwr_slope:.6f}"
                return ChillerIntent(
                    n_target=n_on + 1,
                    reason=f"stage_up(plr_and_chwr_rising)[slope={slope_text}]",
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )
            return ChillerIntent(
                n_target=n_on,
                reason=f"hold(stage_up_gated_chwr_not_rising)[{tight_reason}]",
                utilization=util,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        night_stage_down_intent = self._night_stage_down_intent(
            s=s,
            st=st,
            on_list=on_list,
            active_cap=active_cap,
            utilization=util,
            tight=tight,
            control_ref=control_ref,
        )
        if night_stage_down_intent is not None:
            return night_stage_down_intent

        lower_stage_can_cover = (
            n_on > self.cfg.min_on_units
            and self._has_feasible_combo_for_count(
                s,
                n_on - 1,
                control_ref,
                margin_ratio=1.0,
            )
        )

        if util < self.cfg.down_th and n_on > self.cfg.min_on_units:
            if chwr_value is None:
                return ChillerIntent(
                    n_target=n_on,
                    reason="hold(stage_down_gated_no_chwr)",
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )
            if chwr_value >= self.cfg.stage_down_max_chwr_c:
                return ChillerIntent(
                    n_target=n_on,
                    reason=(
                        "hold(stage_down_gated_chwr_not_low)"
                        f"[chwr={chwr_value:.2f}]"
                    ),
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )
            if (
                self.cfg.block_stage_down_when_chwr_rising
                and (
                    chwr_slope is None
                    or chwr_slope > 0.0
                )
            ):
                slope_text = "unknown" if chwr_slope is None else f"{chwr_slope:.6f}"
                return ChillerIntent(
                    n_target=n_on,
                    reason=(
                        "hold(stage_down_gated_chwr_rising)"
                        f"[slope={slope_text}]"
                    ),
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )
            if not lower_stage_can_cover:
                return ChillerIntent(
                    n_target=n_on,
                    reason="hold(stage_down_gated_lower_stage_capacity_insufficient)",
                    utilization=util,
                    active_capacity_kw=active_cap,
                    tight=tight,
                    l_ref_kw=control_ref,
                )
            return ChillerIntent(
                n_target=n_on - 1,
                reason="stage_down(low_plr_chwr_ok_capacity_ok)",
                utilization=util,
                active_capacity_kw=active_cap,
                tight=tight,
                l_ref_kw=control_ref,
            )

        return ChillerIntent(
            n_target=n_on,
            reason="hold(persist_ref)",
            utilization=util,
            active_capacity_kw=active_cap,
            tight=tight,
            l_ref_kw=control_ref,
        )

    # ---------- allocate which units ----------
    def allocate(
        self,
        s: Sensors,
        st: ChillerState,
        n_target: int,
        required_capacity_tier: Optional[str] = None,
        capacity_reference_kw: Optional[float] = None,
    ) -> ChillerProposal:
        now = s.ts

        on_now = self.running_units(s)
        off_now = [c for c in self.cfg.chillers if _get(s.chiller_on, c, 0) == 0]

        pred_seq, dt_pred_s = self._get_pred_series(s)
        if capacity_reference_kw is not None:
            pred_seq = [float(capacity_reference_kw)]
        l_max = max(max(pred_seq) if pred_seq else 0.0, float(s.load_kw or 0.0))
        large_small_capacity_upgrade_risk = (
            n_target == len(on_now) == 2
            and self._large_small_capacity_upgrade_risk_active(s, on_now, l_max)
        )

        # Optional safety mode: keep current combo when stage count is unchanged.
        if (
            n_target == len(on_now)
            and self.cfg.keep_current_when_stage_count_unchanged
            and not large_small_capacity_upgrade_risk
            and not any(self.is_permanently_disabled(c) for c in on_now)
            and (
                required_capacity_tier is None
                or self._capacity_tier_name(on_now) == required_capacity_tier
            )
        ):
            return ChillerProposal(start=[], stop=[])

        def can_start(c: str) -> bool:
            if not self.is_available_for_control(s, c):
                return False
            last_off = st.last_off_ts.get(c, -10**18)
            if (now - last_off) >= self.cfg.min_off_s:
                return True
            return large_small_capacity_upgrade_risk and self._is_large_unit(c)

        def can_stop(c: str) -> bool:
            # A permanently disabled unit must be removable even though it is
            # intentionally unavailable for starting or normal allocation.
            if self.is_permanently_disabled(c):
                return True
            # 只有可自动控制的运行机组才允许被停
            if not self.is_available_for_control(s, c):
                return False
            last_on = st.last_on_ts.get(c, -10**18)
            return (now - last_on) >= self.cfg.min_on_s

        off_candidates = [c for c in off_now if can_start(c)]
        on_candidates = [c for c in on_now if can_stop(c)]

        # 当前在运行但此刻不允许停止的机组，视为 fixed_on
        fixed_on = [c for c in on_now if c not in on_candidates]

        if len(fixed_on) > n_target:
            return ChillerProposal(start=[], stop=[])

        H = max(1, min(len(pred_seq), math.ceil(self.cfg.plan_horizon_s / max(dt_pred_s, 1))))
        pred_seq = pred_seq[:H]

        pool = sorted(
            c
            for c in set(on_candidates + off_candidates)
            if not self.is_permanently_disabled(c)
        )
        choose_k = n_target - len(fixed_on)

        if choose_k < 0 or choose_k > len(pool):
            return ChillerProposal(start=[], stop=[])

        best_set = None
        best_key: Optional[Tuple[float, Tuple[int, ...], int]] = None
        on_now_signature = self._capacity_signature(on_now)
        on_now_runtime = sum(st.runtime_s.get(c, 0) for c in on_now)
        morning_large_small_risk = (
            n_target == 2
            and self._is_large_small_combo(on_now)
            and self._morning_large_small_risk_active(s, st, l_max)
        )
        prefer_large_small = (
            n_target == 2
            and self._daytime_large_small_preference_active(s)
            and not morning_large_small_risk
            and required_capacity_tier is None
        )
        preferred_large_small_feasible = False
        if prefer_large_small:
            for extra in itertools.combinations(pool, choose_k):
                candidate = sorted(set(list(fixed_on) + list(extra)))
                if (
                    self._is_large_small_combo(candidate)
                    and self._soft_effective_capacity_kw(s, candidate) >= l_max
                ):
                    preferred_large_small_feasible = True
                    break

        def step_score(load_t: float, cap_sum: float, plr_limit: float) -> float:
            plr = load_t / max(cap_sum, 1e-6)
            if plr > plr_limit:
                return float("inf")
            if plr < self.cfg.plr_min:
                # Very low load should not make every reduced-stage candidate
                # infeasible. Penalize under-loading, but still allow the
                # controller to pick the least-bad one-unit combination.
                return (self.cfg.plr_min - plr) * 100.0 + abs(plr - self.cfg.best_plr) * 20.0
            return abs(plr - self.cfg.best_plr) * 100.0

        for extra in itertools.combinations(pool, choose_k):
            subset = list(fixed_on) + list(extra)
            subset = sorted(list(set(subset)))

            if (
                required_capacity_tier is not None
                and self._capacity_tier_name(subset) != required_capacity_tier
            ):
                continue

            cap_sum = sum(self.cfg.cap_kw.get(c, 0.0) for c in subset)
            if cap_sum <= 0:
                continue
            scoring_cap_sum = max(cap_sum, self._soft_effective_capacity_kw(s, subset))
            plr_limit = float(self.cfg.plr_max)
            if (
                required_capacity_tier == "one_large"
                and self._is_single_large_combo(subset)
                and self.cfg.night_stage_down_max_load_kw is not None
                and self._hour_in_window(
                    self._local_hour(s.ts),
                    self.cfg.night_stage_down_start_hour,
                    self.cfg.night_stage_down_end_hour,
                )
            ):
                # Keep the night downshift load limit feasible without relaxing
                # the normal PLR limit for other staging decisions.
                plr_limit = max(
                    plr_limit,
                    min(1.0, float(self.cfg.night_stage_down_max_load_kw) / scoring_cap_sum),
                )

            if (
                preferred_large_small_feasible
                and not self._is_large_small_combo(subset)
            ):
                continue

            if morning_large_small_risk and self._is_large_small_combo(subset):
                continue

            if self._soft_effective_capacity_kw(s, subset) < l_max:
                continue

            score = 0.0
            w = 1.0
            feasible = True
            for Lt in pred_seq:
                sc = step_score(Lt, scoring_cap_sum, plr_limit)
                if math.isinf(sc):
                    feasible = False
                    break
                score += w * sc
                w *= self.cfg.w_decay

            if not feasible:
                continue

            n_start = sum(1 for c in subset if c in off_now)
            n_stop = sum(1 for c in on_now if c not in subset)

            subset_signature = self._capacity_signature(subset)
            subset_runtime = sum(st.runtime_s.get(c, 0) for c in subset)
            is_same_capacity_switch = (
                self.cfg.same_capacity_rotation_enabled
                and tuple(subset) != tuple(on_now)
                and subset_signature == on_now_signature
            )

            if is_same_capacity_switch:
                runtime_gap_s = on_now_runtime - subset_runtime
                if runtime_gap_s >= self.cfg.same_capacity_rotation_min_gap_s:
                    score += (
                        self.cfg.same_capacity_rotation_start_penalty * n_start
                        + self.cfg.same_capacity_rotation_stop_penalty * n_stop
                    )
                    score -= self.cfg.same_capacity_rotation_bonus
                else:
                    score += (
                        self.cfg.start_penalty * n_start
                        + self.cfg.stop_penalty * n_stop
                    )
            else:
                score += self.cfg.start_penalty * n_start + self.cfg.stop_penalty * n_stop

            candidate_key = (
                score,
                self._weekly_big_rank_tuple(subset, now),
                subset_runtime,
            )
            if best_key is None or candidate_key < best_key:
                best_key = candidate_key
                best_set = subset

        if best_set is None:
            return ChillerProposal(start=[], stop=[])

        start = [c for c in best_set if c in off_now]
        stop = [c for c in on_now if c not in best_set]

        return ChillerProposal(start=start, stop=stop)

    def step(self, s: Sensors, st: ChillerState) -> ChillerOutput:
        intent = self.decide_count(s, st)
        proposal = self.allocate(s, st, intent.n_target)
        return ChillerOutput(intent=intent, proposal=proposal)

    def update_trend_state(self, s: Sensors, st: ChillerState) -> None:
        if s.chwr_c is not None:
            st.last_chwr_c = float(s.chwr_c)
            st.last_ts = int(s.ts)
            st.last_chwr_quality = str(
                getattr(s, "chwr_quality", "unavailable") or "unavailable"
            )
