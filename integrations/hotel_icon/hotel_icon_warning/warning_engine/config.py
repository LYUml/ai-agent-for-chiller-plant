from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from warning_engine.models import CanonicalPoint, RawPoint, RuleSpec, WarningEngineConfig


RULE_KNOWN_FIELDS = {
    "id",
    "name",
    "type",
    "point",
    "severity",
    "category",
    "advice",
}


def load_warning_engine_config(path: str | Path) -> WarningEngineConfig:
    """读取项目配置；如果点位映射或规则引用了不存在的点位，提前报错。"""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("url","bucket","org","measurement"):
        value = os.getenv("HOTELICON_INFLUX_"+key.upper())
        if value:
            payload.setdefault("data_source",{})["measurement" if key=="measurement" else "influx_"+key] = value
    for key, env in (("from_email","EMAIL_FROM"),("to_email","EMAIL_TO"),("smtp_host","SMTP_HOST"),
                     ("smtp_user","SMTP_USER"),("smtp_password","SMTP_PASSWORD"),("smtp_port","SMTP_PORT")):
        value = os.getenv("HOTELICON_"+env)
        if value:
            payload.setdefault("notification",{})[key] = value
    expanded_payload = _expand_assets_and_templates(payload)
    raw_points = {
        raw_id: RawPoint(
            id=raw_id,
            source_name=str(raw_payload["source_name"]),
            unit=str(raw_payload.get("unit", "")),
        )
        for raw_id, raw_payload in expanded_payload.get("raw_points", {}).items()
    }
    canonical_points = {
        name: CanonicalPoint(name=name, raw=str(point_payload["raw"]))
        for name, point_payload in expanded_payload.get("canonical_points", {}).items()
    }
    _validate_canonical_points(raw_points, canonical_points)
    rules = [_parse_rule(rule_payload) for rule_payload in expanded_payload.get("rules", [])]
    _validate_rules(canonical_points, rules)
    return WarningEngineConfig(
        data_source=dict(expanded_payload.get("data_source", {})),
        raw_points=raw_points,
        canonical_points=canonical_points,
        rules=rules,
        notification=dict(expanded_payload.get("notification", {})),
        expected_equipment_sources=dict(expanded_payload.get("expected_equipment_sources", {})),
    )


def build_raw_point_list(config: WarningEngineConfig) -> list[str]:
    """返回需要从数据源读取的原始点位名，并去重。"""

    return list(dict.fromkeys(point.source_name for point in config.raw_points.values()))


def _parse_rule(rule_payload: dict[str, Any]) -> RuleSpec:
    # 保持规则可扩展：固定字段以外的内容都放进 params，给不同 rule type 使用。
    params = {key: value for key, value in rule_payload.items() if key not in RULE_KNOWN_FIELDS}
    return RuleSpec(
        id=str(rule_payload["id"]),
        name=str(rule_payload.get("name") or rule_payload["id"]),
        type=str(rule_payload["type"]),
        point=str(rule_payload["point"]),
        severity=str(rule_payload.get("severity", "warning")),
        category=str(rule_payload.get("category", "operation")),
        advice=str(rule_payload.get("advice", "请现场检查相关设备和点位。")),
        params=params,
    )


def _expand_assets_and_templates(payload: dict[str, Any]) -> dict[str, Any]:
    # 兼容旧配置：如果没有 assets/rule_templates，就原样走 raw_points/canonical_points/rules。
    if "assets" not in payload and "rule_templates" not in payload:
        return payload

    expanded = dict(payload)
    raw_points = dict(payload.get("raw_points", {}))
    canonical_points = dict(payload.get("canonical_points", {}))
    raw_from_asset, canonical_from_asset, asset_index = _expand_assets(payload.get("assets", {}))
    raw_points.update(raw_from_asset)
    canonical_points.update(canonical_from_asset)
    rules = list(payload.get("rules", []))
    rules.extend(_expand_rule_templates(payload.get("rule_templates", []), asset_index))
    expanded["raw_points"] = raw_points
    expanded["canonical_points"] = canonical_points
    expanded["rules"] = rules
    return expanded


def _expand_assets(assets: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[dict[str, Any]]]]:
    raw_points: dict[str, Any] = {}
    canonical_points: dict[str, Any] = {}
    asset_index: dict[str, list[dict[str, Any]]] = {"site": [], "plant": [], "zones": [], "equipment": []}

    plant = dict(assets.get("plant") or {})
    if plant:
        plant_asset = {
            "scope": "plant",
            "id": "plant",
            "name": str(plant.get("name") or "Plant"),
            "type": str(plant.get("type") or "plant"),
            "points": dict(plant.get("points") or {}),
        }
        asset_index["plant"].append(plant_asset)
        _add_asset_points(raw_points, canonical_points, plant_asset)

    for zone in assets.get("zones", []) or []:
        zone_asset = {
            "scope": "zone",
            "id": str(zone["id"]),
            "name": str(zone.get("name") or zone["id"]),
            "type": str(zone.get("type") or "zone"),
            "points": dict(zone.get("points") or {}),
        }
        asset_index["zones"].append(zone_asset)
        _add_asset_points(raw_points, canonical_points, zone_asset)

    for equipment in assets.get("equipment", []) or []:
        equipment_asset = {
            "scope": "equipment",
            "id": str(equipment["id"]),
            "name": str(equipment.get("name") or equipment["id"]),
            "type": str(equipment.get("type") or "equipment"),
            "points": dict(equipment.get("points") or {}),
        }
        asset_index["equipment"].append(equipment_asset)
        _add_asset_points(raw_points, canonical_points, equipment_asset)

    return raw_points, canonical_points, asset_index


def _add_asset_points(raw_points: dict[str, Any], canonical_points: dict[str, Any], asset: dict[str, Any]) -> None:
    for point_key, point_payload in asset["points"].items():
        raw_id = _raw_point_id(asset, str(point_key))
        canonical_name = _canonical_point_name(asset, str(point_key))
        raw_points[raw_id] = {
            "source_name": str(point_payload["source_name"]),
            "unit": str(point_payload.get("unit", "")),
        }
        canonical_points[canonical_name] = {"raw": raw_id}


def _expand_rule_templates(rule_templates: list[dict[str, Any]], asset_index: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for template in rule_templates:
        apply_to = str(template.get("apply_to", "site"))
        if apply_to == "site":
            rules.append(_rule_from_template(template, None, point="*"))
        elif apply_to == "plant":
            for asset in asset_index["plant"]:
                rules.append(_expand_template_for_asset(template, asset, suffix=False))
        elif apply_to == "zones":
            for asset in asset_index["zones"]:
                rules.append(_expand_template_for_asset(template, asset, suffix=True))
        elif apply_to == "equipment":
            for asset in _matching_equipment(template, asset_index["equipment"]):
                rules.append(_expand_template_for_asset(template, asset, suffix=True))
        else:
            raise ValueError(f"unknown rule template apply_to: {apply_to}")
    return rules


def _matching_equipment(template: dict[str, Any], equipment_assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    asset_types = template.get("asset_types")
    if not asset_types:
        return equipment_assets
    allowed = {str(asset_type) for asset_type in asset_types}
    return [asset for asset in equipment_assets if asset["type"] in allowed]


def _expand_template_for_asset(template: dict[str, Any], asset: dict[str, Any], *, suffix: bool) -> dict[str, Any]:
    point_key = str(template["point"])
    _require_asset_point(asset, point_key)
    condition_point_key = template.get("condition_point")
    if condition_point_key:
        _require_asset_point(asset, str(condition_point_key))
    suppress_point_key = template.get("suppress_when_point")
    if suppress_point_key:
        _require_asset_point(asset, str(suppress_point_key))
    rule = _rule_from_template(template, asset, point=_canonical_point_name(asset, point_key), suffix=suffix)
    if condition_point_key:
        rule["condition_point"] = _canonical_point_name(asset, str(condition_point_key))
    if suppress_point_key:
        rule["suppress_when_point"] = _canonical_point_name(asset, str(suppress_point_key))
    return rule


def _rule_from_template(
    template: dict[str, Any],
    asset: dict[str, Any] | None,
    *,
    point: str,
    suffix: bool = False,
) -> dict[str, Any]:
    ignored = {"apply_to", "asset_types"}
    rule = {key: value for key, value in template.items() if key not in ignored}
    base_id = str(template["id"])
    if suffix and asset is not None:
        rule["id"] = f"{base_id}_{asset['id']}"
    else:
        rule["id"] = base_id
    rule["point"] = point
    if asset is not None and "name" in rule:
        rule["name"] = str(rule["name"]).format(asset_id=asset["id"], asset_name=asset["name"], asset_type=asset["type"])
    return rule


def _require_asset_point(asset: dict[str, Any], point_key: str) -> None:
    if point_key in asset["points"]:
        return
    raise ValueError(f"{asset['scope']} {asset['id']} missing point {point_key}")


def _raw_point_id(asset: dict[str, Any], point_key: str) -> str:
    return f"raw_{_canonical_point_name(asset, point_key).replace('.', '_')}"


def _canonical_point_name(asset: dict[str, Any], point_key: str) -> str:
    if asset["scope"] == "plant":
        return f"plant.{point_key}"
    if asset["scope"] == "zone":
        return f"zone.{asset['id']}.{point_key}"
    return f"equipment.{asset['id']}.{point_key}"


def _validate_canonical_points(
    raw_points: dict[str, RawPoint],
    canonical_points: dict[str, CanonicalPoint],
) -> None:
    for point in canonical_points.values():
        if point.raw not in raw_points:
            raise ValueError(f"canonical point {point.name} references unknown raw point {point.raw}")


def _validate_rules(canonical_points: dict[str, CanonicalPoint], rules: list[RuleSpec]) -> None:
    for rule in rules:
        # 整批数据中断规则检查的是全量 history，不是某一个单点。
        if rule.point == "*" and rule.type in {"stale_all_points", "expected_equipment_mismatch"}:
            if rule.type == "expected_equipment_mismatch":
                _validate_expected_equipment_rule(canonical_points, rule)
            continue
        if rule.point not in canonical_points:
            raise ValueError(f"rule {rule.id} references unknown canonical point {rule.point}")
        condition_point = rule.params.get("condition_point")
        if condition_point and str(condition_point) not in canonical_points:
            raise ValueError(f"rule {rule.id} references unknown condition canonical point {condition_point}")
        suppress_point = rule.params.get("suppress_when_point")
        if suppress_point and str(suppress_point) not in canonical_points:
            raise ValueError(f"rule {rule.id} references unknown suppress canonical point {suppress_point}")


def _validate_expected_equipment_rule(canonical_points: dict[str, CanonicalPoint], rule: RuleSpec) -> None:
    actual_points = dict(rule.params.get("actual_points") or {})
    for equipment_id, actual_point in actual_points.items():
        if str(actual_point) not in canonical_points:
            raise ValueError(
                f"rule {rule.id} actual point for {equipment_id} references unknown canonical point {actual_point}"
            )
