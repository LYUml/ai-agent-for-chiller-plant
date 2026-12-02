"""Render Chinese cooling-tower notifications without any transport side effects."""

import os
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from math import isfinite
from numbers import Real

from .decision import Advice, StatusAlert

APPROVED_RECIPIENTS = tuple(x.strip() for x in os.getenv("HOTELICON_CT_EMAIL_TO","").split(",") if x.strip())

_HKT = timezone(timedelta(hours=8))
_EMAIL_KINDS = frozenset({
    "recommend_reduce", "recommend_increase", "open_extra_tower",
    "retain_last_fan", "remind_same_action", "recovery", "return_unavailable",
})
_STATUS_EMAIL_KINDS = frozenset({
    "fan_status_fault", "remind_fan_status_fault", "fan_status_recovery",
})
_REASONS = {
    "Two qualifying observations; recommend exactly one fan/speed/tower step.":
        "连续两次估算供水温度满足触发条件，本次只调整一步。",
    "Awaiting observed field execution.": "尚未观察到现场达到上次建议的目标状态。",
    "Retain final running fan; never stop the last fan.": "需保留最后运行风扇。",
    "Two consecutive supply-temperature recovery observations.":
        "连续两次估算供水温度回到解除范围。",
    "Two consecutive return-temperature recovery observations.":
        "连续两次开阀冷却塔有效回水温度均值达到26°C。",
}


def _action(advice: Advice) -> tuple[str, str, str]:
    """Return original kind, target tower and target state, including reminders."""
    kind, tower, target = advice.kind, advice.target_tower, advice.target_state
    context = "Reminder action signature" if kind == "remind_same_action" else "Email action"
    if kind == "remind_same_action":
        signature = advice.action_signature
        if not isinstance(signature, str) or len(signature.split(":")) != 4:
            raise ValueError("Reminder action signature is missing or malformed")
        direction, original, signed_tower, signed_target = signature.split(":")
        expected_direction = {
            "recommend_reduce": "low", "recommend_increase": "high",
            "open_extra_tower": "high",
        }.get(original)
        if (expected_direction is None or direction != expected_direction
                or tower != signed_tower or target != signed_target):
            raise ValueError("Reminder action signature is unsupported or conflicts with target fields")
        kind = original
    if tower not in ("CT1", "CT2", "CT3", "CT4"):
        raise ValueError(f"{context} requires a valid target tower")
    valid = {
        "recommend_reduce": "low" if tower == "CT4" else "one_fan",
        "recommend_increase": "high" if tower == "CT4" else "two_fans",
        "open_extra_tower": "low" if tower == "CT4" else "one_fan",
    }
    if kind not in valid or target != valid[kind]:
        raise ValueError(f"{context} has an unsupported kind or target state")
    return kind, tower, target


def _action_text(kind: str, tower: str) -> str:
    if kind == "open_extra_tower":
        initial = "低速" if tower == "CT4" else "1台风扇"
        return f"按现场SOP投入{tower}，并先开启{initial}"
    if tower == "CT4":
        step = "高速降至低速" if kind == "recommend_reduce" else "低速升至高速"
    else:
        step = "2台风扇减至1台" if kind == "recommend_reduce" else "1台风扇增至2台"
    return f"建议{tower}由{step}"


def build_message(
    advice: Advice | None,
    observed_at_hkt: datetime | str,
    estimated_cw_supply_temp_c: float | None,
    open_towers,
    state_text: str,
    from_email: str | None = None,
    status_alert: StatusAlert | None = None,
    open_return_temp_c: float | None = None,
    other_return_temperatures: dict[str, float] | None = None,
) -> EmailMessage:
    """Build one plain-text notification to the fixed approved recipient pair.

    Naive observation times are interpreted as HKT; aware times are converted.
    Reminder signatures preserve the original one-step action, including tower
    additions. An unrecognized/non-email advice kind is rejected explicitly.
    """
    action_due = advice is not None and advice.kind in _EMAIL_KINDS
    status_due = status_alert is not None and status_alert.kind in _STATUS_EMAIL_KINDS
    if advice is not None and not action_due:
        raise ValueError(f"Unsupported email advice kind: {advice.kind!r}")
    if status_alert is not None and not status_due:
        raise ValueError(f"Unsupported status alert kind: {status_alert.kind!r}")
    if not action_due and not status_due:
        raise ValueError("At least one email-worthy advice or status alert is required")
    if (estimated_cw_supply_temp_c is not None
            and (isinstance(estimated_cw_supply_temp_c, bool)
                 or not isinstance(estimated_cw_supply_temp_c, Real)
                 or not isfinite(estimated_cw_supply_temp_c))):
        raise ValueError("estimated_cw_supply_temp_c must be a finite real number")
    if (action_due and estimated_cw_supply_temp_c is None
            and advice.kind != "return_unavailable" and open_return_temp_c is None):
        raise ValueError("estimated_cw_supply_temp_c must be a finite real number")
    observed = (datetime.fromisoformat(observed_at_hkt)
                if isinstance(observed_at_hkt, str) else observed_at_hkt)
    observed = (observed.replace(tzinfo=_HKT) if observed.tzinfo is None
                else observed.astimezone(_HKT))
    temp = (f"{estimated_cw_supply_temp_c:.1f}"
            if estimated_cw_supply_temp_c is not None else "不可用")
    opened = open_towers if isinstance(open_towers, str) else "、".join(open_towers)
    reason = (_REASONS.get(advice.reason, advice.reason)
              if advice is not None else "") or "按当前供水温度与风扇状态判断。"
    lines = [
        f"观察时间：{observed:%Y-%m-%d %H:%M} HKT",
        f"估算冷却水供水温度：{temp}°C（开放冷却塔供水温度均值）",
        f"原因：{reason}",
        f"开放冷却塔：{opened or '无'}",
        f"当前风扇/状态：{state_text}",
    ]
    low_context = advice is not None and (
        advice.kind in ("recommend_reduce", "retain_last_fan")
        or (advice.action_signature or "").startswith("low:")
        or advice.action_signature == "recovery:low"
    )
    display_temp = f"供水{temp}°C"
    if low_context and open_return_temp_c is not None:
        display_temp = f"回水{open_return_temp_c:.2f}°C"
        lines[1] = f"开阀冷却塔有效回水温度均值：{open_return_temp_c:.2f}°C"
        if advice.kind == "recommend_reduce":
            lines[2] = "原因：连续两次回水温度低于25°C，本次只调整一步。"
    if not action_due:
        towers = "、".join(tower for tower, _ in status_alert.issues)
        if status_alert.kind == "fan_status_recovery":
            subject = f"[Hotel ICON][CT状态恢复] {towers}风扇状态已恢复"
        elif status_alert.kind == "remind_fan_status_fault":
            subject = f"[Hotel ICON][CT状态异常] 再次提醒：{towers}风扇状态异常"
        else:
            subject = f"[Hotel ICON][CT状态异常] {towers}风扇状态异常"
    elif advice.kind == "return_unavailable":
        subject = "[Hotel ICON][CT回水缺测] CT1 单独运行，请核对回水温"
        lines = lines[:1] + ["CT1 单独开阀运行，回水温无法确认，请现场核对。"]
        references = "；".join(f"{tower} {value:.2f}°C"
                              for tower, value in (other_return_temperatures or {}).items())
        lines.append(f"其他塔回水（未确认开阀，仅供参考）：{references or '无有效读数'}。")
    elif advice.kind == "recovery":
        signature = advice.action_signature or ""
        direction = signature.split(":")[-1] if signature.startswith("recovery:") else advice.target_state
        label = {"low": "低温", "high": "高温"}.get(direction, "低温/高温")
        subject = f"[Hotel ICON][CT恢复] {display_temp}，此前{label}建议已关闭"
        signal = "回水" if low_context and open_return_temp_c is not None else "估算供水"
        lines.append(f"{signal}温度已回到解除范围，此前{label}建议已关闭。")
    elif advice.kind == "retain_last_fan":
        subject = f"[Hotel ICON][CT低温] {display_temp}，保留最后运行风扇"
        lines.append("保留最后运行风扇，无进一步减风扇建议。")
    else:
        kind, tower, _ = _action(advice)
        action = _action_text(kind, tower)
        label = "CT低温" if kind == "recommend_reduce" else "CT高温"
        reminder = "再次提醒：" if advice.kind == "remind_same_action" else ""
        subject = f"[Hotel ICON][{label}] {display_temp}，{reminder}{action}"
        lines.append(f"本次操作：{action}。")
        if kind == "recommend_reduce" and tower != "CT4":
            lines.append("具体停F1或F2：按现场轮换安排")
        if advice.kind == "remind_same_action":
            lines.append("再次提醒上次相同操作，请核实现场执行情况。")
            if advice.action_signature:
                lines.append(f"原操作标识：{advice.action_signature}")
        signal = "回水" if low_context and open_return_temp_c is not None else "供水"
        lines.append(f"完成本次操作后，观察30分钟，核对{signal}温度与风扇状态。")
    if status_due:
        lines.append("")
        if status_alert.kind == "fan_status_recovery":
            lines.append("冷塔状态恢复：")
        elif status_alert.kind == "remind_fan_status_fault":
            lines.append("冷塔状态异常（再次提醒）：")
        else:
            lines.append("冷塔状态异常：")
        for tower, points in status_alert.issues:
            point_text = "、".join(points)
            if status_alert.kind == "fan_status_recovery":
                lines.append(f"- {tower}：此前异常点已恢复（{point_text}）")
            else:
                lines.append(f"- {tower}：阀门已开，但状态点缺失或冲突（{point_text}）")
    message = EmailMessage()
    message["To"] = ", ".join(APPROVED_RECIPIENTS)
    if from_email is not None:
        message["From"] = from_email
    message["Subject"] = subject
    message.set_content("\n".join(lines), charset="utf-8")
    from control_online_recommend_email import mail_cards
    return mail_cards.format_mail(message,"CT-ALERT",str(message["Subject"]),state_text,"冷却塔监测 · "+str(observed_at_hkt))
