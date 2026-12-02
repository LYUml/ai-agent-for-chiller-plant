from __future__ import annotations

from email.message import EmailMessage

from warning_engine.models import WarningEvent


def build_warning_engine_email(
    *,
    events: list[WarningEvent],
    from_email: str,
    to_email: str,
    now_hkt: str,
    subject_prefix: str = "Hotel ICON Warning",
) -> EmailMessage:
    msg = EmailMessage()
    count = len(events)
    plural = "warning" if count == 1 else "warnings"
    msg["Subject"] = f"[{subject_prefix}] {count} active {plural} - {now_hkt}"
    msg["From"] = from_email
    msg["To"] = to_email
    msg.set_content(_render_text(events, now_hkt))
    from control_online_recommend_email import mail_cards
    return mail_cards.format_mail(msg,"SITE-ALERT",f"本次 {count} 项告警","按设备 CE 信号及现场告警规则核对","Hotel ICON · "+now_hkt+" HKT")


def _render_text(events: list[WarningEvent], now_hkt: str) -> str:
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
        lines.extend(
            [
                f"{idx}. {event.name}",
                f"- 等级：{event.severity}",
                f"- 类别：{event.category}",
            ]
        )
        if event.canonical_point:
            lines.append(f"- 标准点位：{event.canonical_point}")
        if event.point:
            lines.append(f"- 原始点位：{event.point}")
        if event.current_value is not None:
            lines.append(f"- 当前值：{event.current_value}")
        if event.message:
            lines.append(f"- 条件：{event.message}")
        lines.append(f"- 建议：{event.advice}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
