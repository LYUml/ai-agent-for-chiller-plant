from __future__ import annotations

import html
import mimetypes
from email.message import EmailMessage
from pathlib import Path

from control_online_recommend_email.daily_savings.models import ReportManifest


BASELINE_MODE_NAMES = {
    "two_large": "Summer mode",
    "large_small": "Mid-season mode",
    "one_large": "Winter mode",
}


def build_subject(manifest: ReportManifest) -> str:
    if manifest.status != "valid":
        return f"Hotel ICON Daily Energy-Savings Report | {manifest.date_key} | Data review required"
    return (
        f"Hotel ICON Daily Energy-Savings Report | {manifest.date_key} | "
        f"Saving {manifest.saving_kwh:.1f} kWh ({manifest.saving_pct:.2f}%)"
    )


def build_plain_body(manifest: ReportManifest) -> str:
    value = lambda item, digits=1: "unavailable" if item is None else f"{item:.{digits}f}"
    lines = [
        "Hotel ICON Daily Energy-Savings Report",
        "",
        f"Baseline: {BASELINE_MODE_NAMES.get(manifest.baseline_initial_tier, 'Unavailable')}",
        f"Baseline energy: {value(manifest.baseline_kwh)} kWh",
        f"Current energy: {value(manifest.current_kwh)} kWh",
        f"Saving: {value(manifest.saving_kwh)} kWh ({value(manifest.saving_pct, 2)}%)",
        f"Data completeness: {manifest.completeness_ratio:.1%}",
    ]
    return "\n".join(lines) + "\n"


def build_html_body(manifest: ReportManifest) -> str:
    plain_lines = build_plain_body(manifest).rstrip("\n").split("\n")
    rendered: list[str] = []
    for line in plain_lines:
        if line:
            rendered.append(f'<div class="report-line">{html.escape(line)}</div>')
        else:
            rendered.append('<div class="report-spacer">&nbsp;</div>')
    return '<div style="font-family: \'Times New Roman\', Times, serif; line-height: 1.45">' + "".join(rendered) + "</div>"


def _attach_file(msg: EmailMessage, path: Path) -> None:
    mime_type, _ = mimetypes.guess_type(path.name)
    maintype, subtype = (mime_type or "application/octet-stream").split("/", 1)
    msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)


def build_message(
    manifest: ReportManifest,
    from_email: str,
    to_email: str,
    *,
    audience: str = "personal",
    subject_prefix: str = "",
) -> EmailMessage:
    if not from_email or not to_email:
        raise ValueError("from_email and to_email are required")
    msg = EmailMessage()
    msg["From"] = from_email
    msg["To"] = to_email
    if audience not in {"personal", "general"}:
        raise ValueError(f"unsupported audience: {audience}")
    msg["Subject"] = f"{subject_prefix}{build_subject(manifest)}"
    plain = build_plain_body(manifest)
    msg.set_content(plain)
    msg.add_alternative(build_html_body(manifest), subtype="html")
    paths = (
        (manifest.daily_report_path, manifest.workbook_path)
        if audience == "personal"
        else (manifest.power_report_path,)
    )
    for path in paths:
        if path is None:
            continue
        if path.is_file():
            _attach_file(msg, path)
    from control_online_recommend_email import mail_cards
    return mail_cards.savings(msg,manifest)


def send_report_email(
    msg: EmailMessage,
    *,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str | None,
    smtp_password: str | None,
    use_ssl: bool = True,
) -> None:
    try:
        from control_online_recommend_email.email_recommendation import send_email_message
    except ModuleNotFoundError as exc:
        if exc.name != "email_threading":
            raise
        from control_online_recommend_email import email_threading
        import sys

        sys.modules.setdefault("email_threading", email_threading)
        from control_online_recommend_email.email_recommendation import send_email_message

    send_email_message(
        msg=msg,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=smtp_password,
        use_ssl=use_ssl,
    )
