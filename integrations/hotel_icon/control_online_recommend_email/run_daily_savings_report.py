#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from control_online_recommend_email.daily_savings.email_report import build_message, send_report_email
from control_online_recommend_email.daily_savings.job import load_report_manifest, run_calculation
from control_online_recommend_email.daily_savings.ledger import DeliveryLedger


PROJECT_DIR = Path(__file__).resolve().parents[1]
RUNTIME_DIR = PROJECT_DIR / "control_online_recommend_email" / "runtime" / "daily_savings"
DEFAULT_PERSONAL_RECIPIENT = ""
DEFAULT_OTHER_RECIPIENTS = ""
HK_TZ = ZoneInfo("Asia/Hong_Kong")


def retry_delays() -> tuple[int, ...]:
    return (0, 300, 900)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Email an audited Hotel ICON daily savings report.")
    parser.add_argument("--date", help="HKT accounting date; default is yesterday.")
    parser.add_argument("--result-dir", help="Directory containing the audited per-day artifacts.")
    default_calculation = (
        f"{shlex.quote(sys.executable)} "
        f"{shlex.quote(str(PROJECT_DIR / 'control_effect_analysis' / 'run_daily_audited_savings.py'))} "
        "--date {date} --output-dir {output_dir}"
    )
    parser.add_argument("--calculation-command", default=os.getenv("HOTELICON_DAILY_SAVINGS_CALCULATION_COMMAND", default_calculation))
    parser.add_argument("--calculate", action="store_true", help="Run the audited calculator before loading artifacts.")
    parser.add_argument("--to-email", help="Explicit single delivery target; bypasses default audience split.")
    parser.add_argument("--audience", choices=("personal", "general"), default="personal")
    parser.add_argument("--personal-email", default=os.getenv("HOTELICON_DAILY_SAVINGS_PERSONAL_EMAIL", DEFAULT_PERSONAL_RECIPIENT))
    parser.add_argument("--other-emails", default=os.getenv("HOTELICON_DAILY_SAVINGS_OTHER_EMAILS", DEFAULT_OTHER_RECIPIENTS))
    parser.add_argument("--test-email", action="store_true", help="Prefix the subject with [TEST].")
    parser.add_argument("--from-email", default=os.getenv("HOTELICON_EMAIL_FROM") or os.getenv("HOTELICON_SMTP_USER", ""))
    parser.add_argument("--smtp-host", default=os.getenv("HOTELICON_SMTP_HOST", ""))
    parser.add_argument("--smtp-port", type=int, default=int(os.getenv("HOTELICON_SMTP_PORT", "465")))
    parser.add_argument("--smtp-user", default=os.getenv("HOTELICON_SMTP_USER", ""))
    parser.add_argument("--smtp-password", default=os.getenv("HOTELICON_SMTP_PASSWORD", ""))
    parser.add_argument("--ledger", default=str(RUNTIME_DIR / "delivery.jsonl"))
    parser.add_argument("--send", action="store_true", help="Actually connect to SMTP; default is dry-run.")
    parser.add_argument("--use-existing-smtp-defaults", action="store_true", help="Reuse the existing Hotel ICON email defaults for unattended launchd delivery.")
    parser.add_argument("--force-resend", action="store_true")
    parser.add_argument("--hourly-retry-at", type=int, default=9)
    return parser


def _date_key(value: str | None) -> str:
    if value:
        return dt.date.fromisoformat(value).isoformat()
    return (dt.datetime.now(HK_TZ).date() - dt.timedelta(days=1)).isoformat()


def resolve_delivery_targets(args: argparse.Namespace) -> list[tuple[str, str]]:
    if args.to_email:
        return [(args.audience, args.to_email)]
    general_recipients: list[str] = []
    for value in (args.personal_email, args.other_emails):
        for recipient in value.split(","):
            recipient = recipient.strip()
            if recipient and recipient not in general_recipients:
                general_recipients.append(recipient)
    return [
        ("personal", args.personal_email),
        ("general", ",".join(general_recipients)),
    ]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.use_existing_smtp_defaults:
        from control_online_recommend_email import email_threading

        sys.modules.setdefault("email_threading", email_threading)
        from control_online_recommend_email.email_recommendation import (
            DEFAULT_FROM_EMAIL,
            DEFAULT_SMTP_HOST,
            DEFAULT_SMTP_PASSWORD,
            DEFAULT_SMTP_PORT,
            DEFAULT_SMTP_USER,
        )

        args.smtp_host = args.smtp_host or DEFAULT_SMTP_HOST
        args.smtp_port = args.smtp_port or int(DEFAULT_SMTP_PORT)
        args.smtp_user = args.smtp_user or DEFAULT_SMTP_USER
        args.smtp_password = args.smtp_password or DEFAULT_SMTP_PASSWORD
        args.from_email = args.from_email or DEFAULT_FROM_EMAIL
    date_key = _date_key(args.date)
    result_dir = Path(args.result_dir or (RUNTIME_DIR / "artifacts" / date_key)).expanduser().resolve()
    ledger = DeliveryLedger(args.ledger)
    started_at = time.time()
    ledger.append({"date_key": date_key, "event": "calculation_started", "attempt": ledger.next_attempt(date_key), "started_at": started_at})
    if args.calculate:
        command = [part.format(date=date_key, output_dir=str(result_dir)) for part in shlex.split(args.calculation_command)]
        run_calculation(command, cwd=PROJECT_DIR)
    manifest = load_report_manifest(result_dir, date_key, calculation_started_at=started_at if args.calculate else 0)
    sender = args.from_email or args.smtp_user or "hotel-icon@localhost"
    if not args.send and not (args.to_email or args.personal_email or args.other_emails):
        args.to_email = "preview@localhost"
    targets = resolve_delivery_targets(args)
    pending = [
        (audience, recipient)
        for audience, recipient in targets
        if args.force_resend or not ledger.was_delivered(date_key, audience)
    ]
    if not pending:
        print(json.dumps({"date_key": date_key, "delivery_status": "skipped_already_delivered"}))
        return 0
    if not args.send:
        previews = []
        for audience, recipient in pending:
            msg = build_message(
                manifest, sender, recipient, audience=audience,
                subject_prefix="[TEST] " if args.test_email else "",
            )
            previews.append({
                "audience": audience,
                "recipient": recipient,
                "subject": str(msg["Subject"]),
                "body": msg.get_body(preferencelist=("plain",)).get_content(),
                "attachments": [part.get_filename() for part in msg.iter_attachments()],
            })
        print(json.dumps({"date_key": date_key, "deliveries": previews, "delivery_status": "dry_run"}, ensure_ascii=False, indent=2))
        return 0
    if not args.from_email and not args.smtp_user:
        raise ValueError("HOTELICON_EMAIL_FROM or HOTELICON_SMTP_USER is required for live delivery")
    results = []
    for audience, recipient in pending:
        msg = build_message(
            manifest, sender, recipient, audience=audience,
            subject_prefix="[TEST] " if args.test_email else "",
        )
        last_error: Exception | None = None
        for attempt, delay in enumerate(retry_delays(), start=1):
            if delay:
                time.sleep(delay)
            try:
                send_report_email(msg, smtp_host=args.smtp_host, smtp_port=args.smtp_port, smtp_user=args.smtp_user or None, smtp_password=args.smtp_password or None)
                event = "manual_resend" if args.force_resend else "delivered"
                ledger.append({
                    "date_key": date_key, "audience": audience, "event": event,
                    "attempt": ledger.next_attempt(date_key, audience), "smtp_attempt": attempt,
                    "subject": str(msg["Subject"]), "recipient": recipient,
                })
                results.append({"audience": audience, "recipient": recipient, "delivery_status": event})
                break
            except Exception as exc:
                last_error = exc
                ledger.append({
                    "date_key": date_key, "audience": audience, "event": "send_failed",
                    "attempt": ledger.next_attempt(date_key, audience), "smtp_attempt": attempt,
                    "recipient": recipient, "error": str(exc),
                })
        else:
            raise RuntimeError(f"email delivery failed after three attempts for {audience}") from last_error
    print(json.dumps({"date_key": date_key, "deliveries": results}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
