from __future__ import annotations

from email.message import EmailMessage
from typing import Any, Dict, Iterable, List


ACTION_BY_RULE_ID = {
    "data_gap": "检查 site 数据链路 / Influx / BMS 通讯。",
    "manual_command_no_response": "检查现场手自动模式、对应设备状态、水泵、阀位和BMS执行记录。",
    "high_return_temp": "检查供冷能力、冷机运行、泵/阀状态。",
    "zone_low_flow": "检查对应分区环路阀门、水泵、过滤器、是否失水/失流。",
    "low_delta_t": "检查对应分区流量、末端换热和传感器读数。",
    "fault_alarm": "检查设备 fault alarm，并按现场流程处理。",
}


def build_warning_email_message(
    *,
    events: Iterable[Dict[str, Any]],
    from_email: str,
    to_email: str,
    now_hkt: str,
    subject_prefix: str = "Hotel ICON Warning",
) -> EmailMessage:
    event_list = list(events)
    active_count = len(event_list)
    msg = EmailMessage()
    plural = "warning" if active_count == 1 else "warnings"
    msg["Subject"] = f"[{subject_prefix}] {active_count} active {plural} - {now_hkt}"
    msg["From"] = from_email
    msg["To"] = to_email
    msg.set_content(_render_plain_text(event_list, now_hkt))
    from control_online_recommend_email import mail_cards
    return mail_cards.format_mail(msg,"SITE-ALERT",f"本次 {active_count} 项告警","按现场点位与告警规则核对","Hotel ICON · "+now_hkt+" HKT")


def _render_plain_text(events: List[Dict[str, Any]], now_hkt: str) -> str:
    lines = [
        "Hotel ICON Site Warning",
        "",
        f"Time: {now_hkt} HKT",
        f"当前 Active Warning：{len(events)} 条",
        "",
    ]
    if not events:
        lines.append("当前没有 active warning。")
        return "\n".join(lines)

    for idx, event in enumerate(events, start=1):
        rule_id = str(event.get("rule_id", "unknown"))
        lines.extend(
            [
                f"{idx}. {event.get('name', rule_id)}",
                f"- 等级：{event.get('severity', 'warning')}",
                f"- 类别：{event.get('category', 'unknown')}",
            ]
        )
        if event.get("point"):
            lines.append(f"- 点位：{event['point']}")
        if event.get("target_equipment"):
            lines.append(f"- 设备：{event['target_equipment']}")
        if event.get("current_value") is not None:
            lines.append(f"- 当前值：{event['current_value']}")
        if event.get("message"):
            lines.append(f"- 条件：{event['message']}")
        lines.append(f"- 建议：{ACTION_BY_RULE_ID.get(rule_id, '请现场检查相关设备和点位。')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
