from __future__ import annotations

import argparse
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

WARNING_ROOT = Path(__file__).resolve().parents[1]
if str(WARNING_ROOT) not in sys.path:
    # 让 Spyder 直接 runfile 也能找到 warning_engine 包，不用手动设置 PYTHONPATH。
    sys.path.insert(0, str(WARNING_ROOT))

from warning_engine.config import load_warning_engine_config
from warning_engine.email_renderer import build_warning_engine_email
from warning_engine.expected_reader import build_expected_equipment_context
from warning_engine.influx_reader import WarningEngineInfluxReader, wide_influx_frame_to_raw_long
from warning_engine.mapper import map_raw_history_to_canonical
from warning_engine.rule_engine import evaluate_rules
from warning_engine.state import load_state, save_state, update_state


HK_TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT_CONFIG_JSON = WARNING_ROOT / "warning_config.json"
DEFAULT_RUNTIME_DIR = WARNING_ROOT / "runtime"


def build_warning_engine_email_from_history(
    *,
    raw_history: pd.DataFrame,
    config_json: str | Path,
    state_json: str | Path,
    now_utc: Any,
    persist_state: bool,
    record_notification: bool = True,
    expected_context: dict[str, Any] | None = None,
) -> tuple[EmailMessage, list[Any]]:
    """完成 raw 数据映射、规则计算、状态更新，并生成邮件内容。"""

    config = load_warning_engine_config(config_json)
    canonical_history = map_raw_history_to_canonical(raw_history, config)
    active_events = evaluate_rules(
        canonical_history,
        config.rules,
        now_utc=now_utc,
        expected_context=expected_context,
    )
    # 次数上限由项目配置决定；未配置时兼容原有的无限重复提醒。
    configured_limit = config.notification.get("max_notifications_per_incident")
    state, notifiable_events = update_state(
        load_state(state_json),
        active_events,
        now_utc=now_utc,
        repeat_interval_minutes=int(config.notification.get("repeat_interval_minutes", 60)),
        record_notification=record_notification,
        max_notifications_per_incident=int(configured_limit) if configured_limit is not None else None,
    )
    if persist_state:
        save_state(state_json, state)
    msg = build_warning_engine_email(
        events=notifiable_events,
        from_email=str(config.notification.get("from_email", "")),
        to_email=str(config.notification.get("to_email", "")),
        now_hkt=_format_hkt(now_utc),
    )
    return msg, notifiable_events


def load_raw_history_for_cli(
    *,
    point_history_csv: str | Path | None,
    config_json: str | Path,
    from_influx: bool,
    now_utc: Any,
    history_minutes: int | None,
    influx_token: str | None,
) -> pd.DataFrame:
    config = load_warning_engine_config(config_json)
    data_source = config.data_source
    use_influx = from_influx or (point_history_csv is None and str(data_source.get("type", "")).lower() == "influx")
    if not use_influx:
        if point_history_csv is None:
            raise ValueError("Use --point-history-csv or configure data_source.type = influx.")
        # CSV 输入主要用于本地调试和规则测试；现场长期运行默认走 Influx。
        return pd.read_csv(point_history_csv)

    token = (
        influx_token
        or str(data_source.get("influx_token") or "")
        or os.getenv("WARNING_INFLUX_TOKEN")
        or os.getenv("HOTELICON_INFLUX_TOKEN")
    )
    if not token:
        raise ValueError("Missing Influx token. Set --influx-token, WARNING_INFLUX_TOKEN, or data_source.influx_token.")

    now = _to_utc_timestamp(now_utc)
    minutes = int(history_minutes or data_source.get("history_minutes", 90))
    reader = WarningEngineInfluxReader(
        base_url=str(data_source.get("influx_url", "")),
        token=token,
        bucket=str(data_source.get("influx_bucket", "")),
        org=str(data_source.get("influx_org", "")),
    )
    wide = reader.read_points(
        start=(now - pd.Timedelta(minutes=max(1, minutes))).isoformat(),
        stop=now.isoformat(),
        point_names=[point.source_name for point in config.raw_points.values()],
        measurement=str(data_source.get("measurement", "bacnet_points")),
        every=str(data_source.get("every", "1m")),
        point_source=str(data_source.get("point_source", "tag")),
        object_tag=str(data_source.get("object_tag", "object_name")),
        value_field=str(data_source.get("value_field", "present_value")),
    )
    return wide_influx_frame_to_raw_long(wide)


def load_expected_context_for_cli(
    *,
    config_json: str | Path,
    now_utc: Any,
    influx_token: str | None,
) -> dict[str, Any]:
    config = load_warning_engine_config(config_json)
    if not config.expected_equipment_sources:
        return {}
    data_source = config.data_source
    token = (
        influx_token
        or str(data_source.get("influx_token") or "")
        or os.getenv("WARNING_INFLUX_TOKEN")
        or os.getenv("HOTELICON_INFLUX_TOKEN")
    )
    if not token:
        raise ValueError("Missing Influx token for expected equipment source.")
    reader = WarningEngineInfluxReader(
        base_url=str(data_source.get("influx_url", "")),
        token=token,
        bucket=str(data_source.get("influx_bucket", "")),
        org=str(data_source.get("influx_org", "")),
    )
    return build_expected_equipment_context(
        reader=reader,
        bucket=str(data_source.get("influx_bucket", "")),
        now_utc=now_utc,
        sources=config.expected_equipment_sources,
    )


def resolve_state_json(*, cli_state_json: str | None, config_json: str | Path) -> str:
    config = load_warning_engine_config(config_json)
    configured = cli_state_json or str(config.notification.get("state_json") or "")
    if not configured:
        return str(DEFAULT_RUNTIME_DIR / "warning_engine_state.json")
    path = Path(configured)
    if path.is_absolute():
        return str(path)
    return str(WARNING_ROOT / path)


def resolve_send_enabled(*, cli_send: bool, config_json: str | Path, dry_run: bool = False) -> bool:
    if dry_run:
        return False
    config = load_warning_engine_config(config_json)
    return bool(cli_send or config.notification.get("send_email", False))


def send_warning_email_if_needed(
    *,
    msg: EmailMessage,
    events: list[Any],
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
) -> bool:
    if not events:
        return False
    with smtplib.SMTP_SSL(smtp_host, smtp_port) as server:
        if smtp_user:
            server.login(smtp_user, smtp_password or "")
        server.send_message(msg)
    return True


def format_dry_run_email(msg: EmailMessage, *, notifiable_count: int) -> str:
    return "\n".join(
        [
            f"Subject: {msg.get('Subject', '')}",
            f"From: {msg.get('From', '')}",
            f"To: {msg.get('To', '')}",
            "",
            msg.get_content().rstrip(),
            "",
            f"notifiable_warning_count={notifiable_count}",
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one generic warning-engine check.")
    parser.add_argument("--config-json", default=str(DEFAULT_CONFIG_JSON))
    parser.add_argument("--point-history-csv")
    parser.add_argument("--from-influx", action="store_true")
    parser.add_argument("--history-minutes", type=int)
    parser.add_argument("--state-json")
    parser.add_argument("--now-utc", default=pd.Timestamp.now(tz="UTC").isoformat())
    parser.add_argument("--influx-token")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print email content and do not send, even if config enables email.")
    parser.add_argument("--smtp-host")
    parser.add_argument("--smtp-port", type=int)
    parser.add_argument("--smtp-user")
    parser.add_argument("--smtp-password")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    config = load_warning_engine_config(args.config_json)
    raw_history = load_raw_history_for_cli(
        point_history_csv=args.point_history_csv,
        config_json=args.config_json,
        from_influx=args.from_influx,
        now_utc=args.now_utc,
        history_minutes=args.history_minutes,
        influx_token=args.influx_token,
    )
    expected_context = {} if args.point_history_csv and not args.from_influx else load_expected_context_for_cli(
        config_json=args.config_json,
        now_utc=args.now_utc,
        influx_token=args.influx_token,
    )
    send_enabled = resolve_send_enabled(cli_send=args.send, config_json=args.config_json, dry_run=args.dry_run)
    state_json = resolve_state_json(cli_state_json=args.state_json, config_json=args.config_json)
    msg, events = build_warning_engine_email_from_history(
        raw_history=raw_history,
        config_json=args.config_json,
        state_json=state_json,
        now_utc=args.now_utc,
        persist_state=send_enabled,
        record_notification=False,
        expected_context=expected_context,
    )

    if not send_enabled:
        print(format_dry_run_email(msg, notifiable_count=len(events)))
        return

    notification = config.notification
    smtp_host = args.smtp_host or str(notification.get("smtp_host") or "")
    smtp_port = int(args.smtp_port or notification.get("smtp_port") or 465)
    smtp_user = args.smtp_user or str(notification.get("smtp_user") or "")
    smtp_password = (
        args.smtp_password
        or str(notification.get("smtp_password") or "")
        or os.getenv("WARNING_SMTP_PASSWORD")
        or os.getenv("HOTELICON_SMTP_PASSWORD")
    )
    sent = send_warning_email_if_needed(
        msg=msg,
        events=events,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=smtp_password,
    )
    if sent:
        # 只有 SMTP 接受邮件后才记录通知时间和次数；失败时下一轮仍可重试。
        build_warning_engine_email_from_history(
            raw_history=raw_history,
            config_json=args.config_json,
            state_json=state_json,
            now_utc=args.now_utc,
            persist_state=True,
            record_notification=True,
            expected_context=expected_context,
        )
        print(f"Warning email sent. notifiable_warning_count={len(events)}")
    else:
        print("No notifiable warnings. Email not sent. notifiable_warning_count=0")


def _to_utc_timestamp(timestamp: Any) -> pd.Timestamp:
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def _format_hkt(timestamp: Any) -> str:
    return _to_utc_timestamp(timestamp).tz_convert(HK_TZ).strftime("%Y-%m-%d %H:%M")


if __name__ == "__main__":
    main()
