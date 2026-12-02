from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class Sensors:
    ts: int  # unix timestamp (s)

    # load & weather
    load_kw: Optional[float] = None
    load_pred_kw: Optional[float] = None
    load_pred_seq_kw: Optional[List[float]] = None   # e.g. [L0, L15, L30, L45]
    load_pred_dt_s: Optional[int] = None             # e.g. 900 (15 min)
    load_pred_24h_seq_kw: Optional[List[float]] = None
    load_pred_24h_dt_s: Optional[int] = None
    load_pred_24h_times_utc: Optional[List[str]] = None
    wbt_c: Optional[float] = None
    outdoor_temp_c: Optional[float] = None
    outdoor_temp_2h_peak_c: Optional[float] = None
    terminal_lobby_c: Optional[float] = None
    terminal_lounge_c: Optional[float] = None
    terminal_comfort_status: str = "unavailable"
    terminal_cold_request: bool = False
    terminal_hot_request: bool = False
    terminal_raise_blocked: bool = False
    terminal_day_downshift_blocked: bool = False
    terminal_night_downshift_blocked: bool = False

    # chilled water
    chws_c: Optional[float] = None
    chwr_c: Optional[float] = None
    chwr_quality: str = "good"
    field_chws_sp_c: Optional[float] = None
    field_chws_sp_source: Optional[str] = None
    dp_chw_kpa: Optional[float] = None
    terminal_valve_max: Optional[float] = None  # 0~1

    # cooling water
    cws_supply_c: Optional[float] = None
    cws_return_c: Optional[float] = None

    # statuses
    chiller_on: Dict[str, int] = field(default_factory=dict)
    chiller_fault: Dict[str, int] = field(default_factory=dict)

    # 新增：是否允许自动控制（建议由在线IO层提前整理好）
    chiller_available: Dict[str, int] = field(default_factory=dict)

    tower_on: Dict[str, int] = field(default_factory=dict)
    tower_fault: Dict[str, int] = field(default_factory=dict)

    pump_on: Dict[str, int] = field(default_factory=dict)      # e.g. {"CHWP":1,"CWP":1}
    pump_fault: Dict[str, int] = field(default_factory=dict)

@dataclass
class Commands:
    # setpoints
    chws_sp_c: Optional[float] = None

    # discrete start/stop
    chiller_start: List[str] = field(default_factory=list)
    chiller_stop: List[str] = field(default_factory=list)
    tower_start: List[str] = field(default_factory=list)
    tower_stop: List[str] = field(default_factory=list)

    # actuator outputs
    chwp_hz: Optional[float] = None
    cwp_hz: Optional[float] = None
    ct_fan_hz: Optional[float] = None

    chwp_stage_idx: Optional[int] = None
    cwp_stage_idx: Optional[int] = None
    ct_fan_stage_idx: Optional[int] = None

    notes: List[str] = field(default_factory=list)
