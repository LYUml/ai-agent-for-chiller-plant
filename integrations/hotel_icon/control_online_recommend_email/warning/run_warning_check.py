from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

CURRENT_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = CURRENT_DIR.parent
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

from warning.email_renderer import build_warning_email_message  # noqa: E402
from warning.influx_reader import (  # noqa: E402
    DEFAULT_INFLUX_URL,
    DEFAULT_BUCKET,
    DEFAULT_MEASUREMENT,
    DEFAULT_OBJECT_TAG,
    DEFAULT_VALUE_FIELD,
    DEFAULT_TOKEN,
    DEFAULT_INFLUX_ORG,
    WarningInfluxReader,
    fetch_warning_point_history_from_influx,
)
from warning.rules import DEFAULT_WARNING_CONFIG, evaluate_warning_rules  # noqa: E402
from warning.state import load_warning_state, save_warning_state, update_warning_state  # noqa: E402


DEFAULT_CONFIG_JSON = CURRENT_DIR / "default_config.json"
DEFAULT_STATE_JSON = PACKAGE_DIR / "runtime" / "warning_state.json"
HK_TZ = ZoneInfo("Asia/Hong_Kong")


def build_warning_email_from_files(
    *,
    point_history_csv: str | Path,
    manual_commands_csv: str | Path | None,
    state_json: str | Path,
    now_utc: Any,
    from_email: str,
    to_email: str,
    config_json: str | Path | None = None,
    repeat_interval_minutes: int = 60,
    send_recovery: bool = True,
    persist_state: bool = True,
) -> Tuple[EmailMessage, list[Dict[str, Any]]]:
    point_history = pd.read_csv(point_history_csv)
    manual_commands = None
    if manual_commands_csv:
        manual_path = Path(manual_commands_csv)
        if manual_path.exists():
            manual_commands = pd.read_csv(manual_path)

    return build_warning_email(
        point_history=point_history,
        manual_commands=manual_commands,
        state_json=state_json,
        now_utc=now_utc,
        from_email=from_email,
        to_email=to_email,
        config_json=config_json,
        repeat_interval_minutes=repeat_interval_minutes,
        send_recovery=send_recovery,
        persist_state=persist_state,
    )


def build_warning_email(
    *,
    point_history: pd.DataFrame,
    manual_commands: pd.DataFrame | None,
    state_json: str | Path,
    now_utc: Any,
    from_email: str,
    to_email: str,
    config_json: str | Path | None = None,
    repeat_interval_minutes: int = 60,
    send_recovery: bool = True,
    persist_state: bool = True,
) -> Tuple[EmailMessage, list[Dict[str, Any]]]:
    config = load_warning_config(config_json)
    active_events = evaluate_warning_rules(
        point_history,
        config,
        now_utc=now_utc,
        manual_commands=manual_commands,
    )
    previous_state = load_warning_state(state_json)
    next_state, notifiable_events = update_warning_state(
        previous_state=previous_state,
        active_events=active_events,
        now_utc=now_utc,
        repeat_interval_minutes=repeat_interval_minutes,
        send_recovery=send_recovery,
    )
    if persist_state:
        save_warning_state(state_json, next_state)
    now_hkt = _format_hkt(now_utc)
    msg = build_warning_email_message(
        events=notifiable_events,
        from_email=from_email,
        to_email=to_email,
        now_hkt=now_hkt,
    )
    return msg, notifiable_events


def load_point_history_for_cli(
    *,
    point_history_csv: str | Path | None,
    from_influx: bool,
    influx_reader: Any,
    config_json: str | Path | None,
    start_utc: str | None,
    stop_utc: str,
    every: str,
    measurement: str,
    point_source: str,
    object_tag: str,
    value_field: str,
) -> pd.DataFrame:
    config = load_warning_config(config_json)
    data_source = config.get("data_source", {}) if isinstance(config, dict) else {}
    use_influx = from_influx or str(data_source.get("type", "")).lower() == "influx"
    if use_influx:
        if start_utc is None:
            raise ValueError("start_utc is required when using Influx data source")
        return fetch_warning_point_history_from_influx(
            reader=influx_reader,
            config=config,
            start_utc=start_utc,
            stop_utc=stop_utc,
            every=every,
            measurement=measurement,
            point_source=point_source,
            object_tag=object_tag,
            value_field=value_field,
        )

    if point_history_csv is None:
        raise ValueError("Use --point-history-csv or --from-influx.")
    return pd.read_csv(point_history_csv)


def load_warning_config(config_json: str | Path | None = None) -> Dict[str, Any]:
    path = Path(config_json) if config_json else DEFAULT_CONFIG_JSON
    if not path.exists():
        return DEFAULT_WARNING_CONFIG
    return json.loads(path.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate Hotel ICON site warnings and render/send email.")
    parser.add_argument("--point-history-csv")
    parser.add_argument("--from-influx", action="store_true", help="Read warning point history directly from InfluxDB.")
    parser.add_argument("--history-minutes", type=int, default=90)
    parser.add_argument("--influx-url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--influx-org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--influx-bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET", DEFAULT_BUCKET))
    parser.add_argument("--influx-token", default=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN))
    parser.add_argument("--influx-measurement", default=os.getenv("HOTELICON_INFLUX_MEASUREMENT", DEFAULT_MEASUREMENT))
    parser.add_argument("--influx-every", default="1m")
    parser.add_argument("--influx-point-source", choices=["tag", "field"], default=os.getenv("HOTELICON_INFLUX_POINT_SOURCE", "tag"))
    parser.add_argument("--influx-object-tag", default=os.getenv("HOTELICON_INFLUX_OBJECT_TAG", DEFAULT_OBJECT_TAG))
    parser.add_argument("--influx-value-field", default=os.getenv("HOTELICON_INFLUX_VALUE_FIELD", DEFAULT_VALUE_FIELD))
    parser.add_argument("--manual-commands-csv")
    parser.add_argument("--config-json", default=str(DEFAULT_CONFIG_JSON))
    parser.add_argument("--state-json")
    parser.add_argument("--now-utc", default=pd.Timestamp.utcnow().isoformat())
    parser.add_argument("--from-email")
    parser.add_argument("--to-email")
    parser.add_argument("--repeat-interval-minutes", type=int)
    parser.add_argument("--no-recovery-email", action="store_true")
    parser.add_argument("--send", action="store_true", help="Actually send SMTP email. Without this flag, print dry-run content.")
    parser.add_argument("--smtp-host")
    parser.add_argument("--smtp-port", type=int)
    parser.add_argument("--smtp-user")
    parser.add_argument("--smtp-password")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    config = load_warning_config(args.config_json)
    data_source = config.get("data_source", {}) if isinstance(config, dict) else {}
    from_email, to_email = resolve_email_addresses(
        cli_from_email=args.from_email,
        cli_to_email=args.to_email,
        config=config,
    )
    if not from_email:
        raise ValueError("Missing from email. Set --from-email, HOTELICON_EMAIL_FROM, or notification.from_email in config.")
    if not to_email:
        raise ValueError("Missing recipient email. Set --to-email, HOTELICON_WARNING_EMAIL_TO, HOTELICON_EMAIL_TO, or notification.to_email in config.")
    send_enabled = resolve_send_enabled(cli_send=args.send, config=config)
    state_json = resolve_state_json(cli_state_json=args.state_json, config=config)
    repeat_interval_minutes = resolve_repeat_interval_minutes(
        cli_repeat_interval_minutes=args.repeat_interval_minutes,
        config=config,
    )
    smtp_host, smtp_port, smtp_user, smtp_password = resolve_smtp_settings(
        cli_smtp_host=args.smtp_host,
        cli_smtp_port=args.smtp_port,
        cli_smtp_user=args.smtp_user,
        cli_smtp_password=args.smtp_password,
        config=config,
    )

    now_utc = pd.Timestamp(args.now_utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.tz_localize("UTC")
    now_utc = now_utc.tz_convert("UTC")
    history_minutes = args.history_minutes
    if history_minutes == build_parser().get_default("history_minutes"):
        history_minutes = int(data_source.get("history_minutes", history_minutes))
    influx_every = args.influx_every
    if influx_every == build_parser().get_default("influx_every"):
        influx_every = str(data_source.get("every", influx_every))
    influx_point_source = args.influx_point_source
    if influx_point_source == build_parser().get_default("influx_point_source"):
        influx_point_source = str(data_source.get("point_source", influx_point_source))

    start_utc = (now_utc - pd.Timedelta(minutes=max(1, history_minutes))).isoformat()
    influx_reader = WarningInfluxReader(
        base_url=args.influx_url,
        token=args.influx_token,
        bucket=args.influx_bucket,
        org=args.influx_org,
    )
    point_history = load_point_history_for_cli(
        point_history_csv=args.point_history_csv,
        from_influx=args.from_influx,
        influx_reader=influx_reader,
        config_json=args.config_json,
        start_utc=start_utc,
        stop_utc=now_utc.isoformat(),
        every=influx_every,
        measurement=args.influx_measurement,
        point_source=influx_point_source,
        object_tag=args.influx_object_tag,
        value_field=args.influx_value_field,
    )
    manual_commands = None
    if args.manual_commands_csv and Path(args.manual_commands_csv).exists():
        manual_commands = pd.read_csv(args.manual_commands_csv)

    msg, events = build_warning_email(
        point_history=point_history,
        manual_commands=manual_commands,
        state_json=state_json,
        now_utc=now_utc,
        from_email=from_email,
        to_email=to_email,
        config_json=args.config_json,
        repeat_interval_minutes=repeat_interval_minutes,
        send_recovery=not args.no_recovery_email,
        persist_state=send_enabled,
    )

    if not send_enabled:
        print(format_dry_run_email(msg, notifiable_count=len(events)))
        return

    sent = send_warning_email_if_needed(
        msg=msg,
        events=events,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=smtp_password,
    )
    if sent:
        print(f"Warning email sent. notifiable_warning_count={len(events)}")
    else:
        print("No notifiable warnings. Email not sent. notifiable_warning_count=0")


def send_warning_email_if_needed(
    *,
    msg: EmailMessage,
    events: list[Dict[str, Any]],
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
) -> bool:
    if not events:
        return False
    _send_email_message(
        msg,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=smtp_password,
    )
    return True


def _send_email_message(
    msg: EmailMessage,
    *,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
) -> None:
    with smtplib.SMTP_SSL(smtp_host, smtp_port) as server:
        if smtp_user:
            server.login(smtp_user, smtp_password or "")
        server.send_message(msg)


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


def resolve_email_addresses(
    *,
    cli_from_email: str | None,
    cli_to_email: str | None,
    config: Dict[str, Any],
) -> tuple[str, str]:
    notification = config.get("notification", {}) if isinstance(config, dict) else {}
    from_email = (
        cli_from_email
        or os.getenv("HOTELICON_EMAIL_FROM")
        or str(notification.get("from_email") or "")
    )
    to_email = (
        cli_to_email
        or os.getenv("HOTELICON_WARNING_EMAIL_TO")
        or os.getenv("HOTELICON_EMAIL_TO")
        or str(notification.get("to_email") or "")
    )
    return from_email, to_email


def resolve_send_enabled(*, cli_send: bool, config: Dict[str, Any]) -> bool:
    notification = config.get("notification", {}) if isinstance(config, dict) else {}
    return bool(cli_send or notification.get("send_email", False))


def resolve_state_json(*, cli_state_json: str | None, config: Dict[str, Any]) -> str:
    if cli_state_json:
        return str(cli_state_json)
    notification = config.get("notification", {}) if isinstance(config, dict) else {}
    configured = str(notification.get("state_json") or "")
    if configured:
        path = Path(configured)
        if path.is_absolute():
            return str(path)
        return str(PACKAGE_DIR / path)
    return str(DEFAULT_STATE_JSON)


def resolve_repeat_interval_minutes(
    *,
    cli_repeat_interval_minutes: int | None,
    config: Dict[str, Any],
) -> int:
    if cli_repeat_interval_minutes is not None:
        return int(cli_repeat_interval_minutes)
    notification = config.get("notification", {}) if isinstance(config, dict) else {}
    return int(notification.get("repeat_interval_minutes") or 60)


def resolve_smtp_settings(
    *,
    cli_smtp_host: str | None,
    cli_smtp_port: int | None,
    cli_smtp_user: str | None,
    cli_smtp_password: str | None,
    config: Dict[str, Any],
) -> tuple[str, int, str, str]:
    notification = config.get("notification", {}) if isinstance(config, dict) else {}
    smtp_host = (
        cli_smtp_host
        or os.getenv("HOTELICON_SMTP_HOST")
        or str(notification.get("smtp_host") or "")
        or ""
    )
    smtp_port = (
        cli_smtp_port
        or _int_from_env("HOTELICON_SMTP_PORT")
        or int(notification.get("smtp_port") or 465)
    )
    smtp_user = (
        cli_smtp_user
        or os.getenv("HOTELICON_SMTP_USER")
        or str(notification.get("smtp_user") or "")
    )
    smtp_password = (
        cli_smtp_password
        or os.getenv("HOTELICON_SMTP_PASSWORD")
        or str(notification.get("smtp_password") or "")
    )
    return smtp_host, int(smtp_port), smtp_user, smtp_password


def _int_from_env(name: str) -> int | None:
    value = os.getenv(name)
    if not value:
        return None
    return int(value)


def _format_hkt(timestamp: Any) -> str:
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert(HK_TZ).strftime("%Y-%m-%d %H:%M")


if __name__ == "__main__":
    main()
