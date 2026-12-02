from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RawPoint:
    # 原始点位：项目现场/BMS/Influx 里的真实点名，例如 B4F-SCHWP-MRT。
    # 这一层以后换项目时最常改，规则层不应该直接引用这些名字。
    id: str
    source_name: str
    unit: str = ""


@dataclass(frozen=True)
class CanonicalPoint:
    # 标准点位：规则使用的稳定名字，例如 plant.chwr_temp。
    # 它通过 raw 字段指向某个 RawPoint，实现“现场点名”和“规则逻辑”解耦。
    name: str
    raw: str


@dataclass(frozen=True)
class RuleSpec:
    # 通用规则定义：id/name/type/point 是固定结构。
    # 不同规则类型自己的参数，例如 threshold、operator、condition_point，统一放到 params。
    id: str
    name: str
    type: str
    point: str
    severity: str = "warning"
    category: str = "operation"
    advice: str = "请现场检查相关设备和点位。"
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WarningEngineConfig:
    # 完整项目配置：数据源、raw 点位、canonical 点位、规则、邮件通知设置。
    # 新项目复用时，engine 代码不变，主要替换这组配置。
    data_source: dict[str, Any]
    raw_points: dict[str, RawPoint]
    canonical_points: dict[str, CanonicalPoint]
    rules: list[RuleSpec]
    notification: dict[str, Any]
    expected_equipment_sources: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WarningEvent:
    # 标准 warning 输出：规则触发后统一变成这个结构。
    # email renderer 和 state 去重逻辑都只处理 WarningEvent，不关心具体规则怎么计算。
    rule_id: str
    name: str
    category: str
    severity: str
    message: str
    point: str | None = None
    canonical_point: str | None = None
    current_value: float | None = None
    advice: str = "请现场检查相关设备和点位。"
    evidence: dict[str, Any] = field(default_factory=dict)
