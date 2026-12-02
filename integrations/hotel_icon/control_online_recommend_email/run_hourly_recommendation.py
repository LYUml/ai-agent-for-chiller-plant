#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from control_email_gate import (
    build_control_signature,
    build_failure_signature,
    clear_failure_incident,
    control_email_decision,
    failure_email_decision,
    initialize_control_signature,
    load_send_state,
    mark_control_email_sent,
    mark_failure_email_sent,
    save_send_state,
)

RUNTIME_DIR = CURRENT_DIR / "runtime"
DEFAULT_LOG_PATH = RUNTIME_DIR / "hourly_recommendation.log"
DEFAULT_RUN_STATUS_PATH = RUNTIME_DIR / "run_online_status.json"
DEFAULT_LAST_COMMAND_PATH = RUNTIME_DIR / "last_command.json"
DEFAULT_CONTROL_EMAIL_SEND_STATE_PATH = RUNTIME_DIR / "control_email_send_state.json"
DEFAULT_CAPACITY_SHADOW_RUNTIME_DIR = RUNTIME_DIR / "capacity_shadow"
DEFAULT_SMTP_HOST = ""
DEFAULT_SMTP_PORT = "465"
DEFAULT_SMTP_USER = ""
DEFAULT_SMTP_PASSWORD = ""
DEFAULT_FROM_EMAIL = ""
DEFAULT_TO_EMAIL = ""
DEFAULT_24H_TO_EMAIL = ""
REQUIRED_RECOMMENDATION_RECIPIENTS = []
REQUIRED_24H_RECIPIENTS = []
DEFAULT_SMTP_SSL = "true"
SCHEDULE_MINUTE = 2
CAPACITY_SHADOW_CATCHUP_TIMEOUT_S = float(os.getenv("HOTELICON_CAPACITY_TIMEOUT_S", "240"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run hotel icon recommendation and email every hour."
    )
    parser.add_argument(
        "--run-now",
        action="store_true",
        help="Run one cycle immediately after startup, then wait for the next scheduled hourly run.",
    )
    parser.add_argument(
        "--disable-email",
        action="store_true",
        help="Only calculate recommendation, do not send email.",
    )
    parser.add_argument(
        "--disable-24h-email",
        action="store_true",
        help="Do not send the separate 24h load forecast email.",
    )
    parser.add_argument(
        "--enable-publish",
        action="store_true",
        help="Allow run_online.py to publish live control commands.",
    )
    parser.add_argument(
        "--email-dry-run",
        action="store_true",
        help="Generate the email but do not actually send it.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one cycle and exit.",
    )
    parser.add_argument(
        "--log-path",
        default=str(DEFAULT_LOG_PATH),
        help="Path to the runtime log file.",
    )
    parser.add_argument(
        "--smtp-host",
        default=os.getenv("HOTELICON_SMTP_HOST") or os.getenv("QGO_SMTP_HOST") or DEFAULT_SMTP_HOST,
        help="SMTP host for email delivery.",
    )
    parser.add_argument(
        "--smtp-port",
        default=os.getenv("HOTELICON_SMTP_PORT") or os.getenv("QGO_SMTP_PORT") or DEFAULT_SMTP_PORT,
        help="SMTP port for email delivery.",
    )
    parser.add_argument(
        "--smtp-user",
        default=os.getenv("HOTELICON_SMTP_USER") or os.getenv("QGO_SMTP_USER") or os.getenv("QGO_SMTP_SENDER") or DEFAULT_SMTP_USER,
        help="SMTP username.",
    )
    parser.add_argument(
        "--smtp-password",
        default=os.getenv("HOTELICON_SMTP_PASSWORD") or os.getenv("QGO_SMTP_PASSWORD") or DEFAULT_SMTP_PASSWORD,
        help="SMTP password.",
    )
    parser.add_argument(
        "--from-email",
        default=os.getenv("HOTELICON_EMAIL_FROM") or os.getenv("QGO_SMTP_SENDER") or DEFAULT_FROM_EMAIL,
        help="Sender email address.",
    )
    parser.add_argument(
        "--to-email",
        default=os.getenv("HOTELICON_EMAIL_TO") or os.getenv("QGO_SMTP_TO") or DEFAULT_TO_EMAIL,
        help="Recipient email address.",
    )
    parser.add_argument(
        "--forecast-24h-to-email",
        default=os.getenv("HOTELICON_24H_EMAIL_TO") or DEFAULT_24H_TO_EMAIL,
        help="Recipient email address for the separate 24h load forecast plot.",
    )
    parser.add_argument(
        "--failure-retry-count",
        type=int,
        default=int(os.getenv("HOTELICON_FAILURE_RETRY_COUNT", "2")),
        help="Number of extra run_online retries inside the high-risk retry window.",
    )
    parser.add_argument(
        "--failure-retry-delay-s",
        type=float,
        default=float(os.getenv("HOTELICON_FAILURE_RETRY_DELAY_S", "300")),
        help="Delay in seconds between run_online retries after a failure.",
    )
    parser.add_argument(
        "--failure-retry-start-hour",
        type=int,
        default=int(os.getenv("HOTELICON_FAILURE_RETRY_START_HOUR", "6")),
        help="Local start hour for high-risk failure retries, inclusive.",
    )
    parser.add_argument(
        "--failure-retry-end-hour",
        type=int,
        default=int(os.getenv("HOTELICON_FAILURE_RETRY_END_HOUR", "10")),
        help="Local end hour for high-risk failure retries, exclusive.",
    )
    return parser


def _now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _append_line(log_path: Path, message: str) -> None:
    timestamp = _now_local().strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _ensure_required_recipients(value: str | None, required: list[str]) -> str:
    recipients: list[str] = []
    for item in (value or "").split(","):
        email = item.strip()
        if email and email not in recipients:
            recipients.append(email)
    for email in required:
        if email not in recipients:
            recipients.append(email)
    return ",".join(recipients)


def _build_env(args: argparse.Namespace) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / ".mplconfig"))
    env["HOTELICON_SMTP_HOST"] = str(args.smtp_host)
    env["HOTELICON_SMTP_PORT"] = str(args.smtp_port)
    if args.smtp_user:
        env["HOTELICON_SMTP_USER"] = str(args.smtp_user)
    if args.smtp_password:
        env["HOTELICON_SMTP_PASSWORD"] = str(args.smtp_password)
    if args.from_email:
        env["HOTELICON_EMAIL_FROM"] = str(args.from_email)
    env["HOTELICON_EMAIL_TO"] = _ensure_required_recipients(
        str(args.to_email),
        REQUIRED_RECOMMENDATION_RECIPIENTS,
    )
    env["HOTELICON_24H_EMAIL_TO"] = _ensure_required_recipients(
        str(args.forecast_24h_to_email),
        REQUIRED_24H_RECIPIENTS,
    )
    env["HOTELICON_SMTP_SSL"] = DEFAULT_SMTP_SSL
    return env


def _run_command(cmd: list[str], env: dict[str, str], log_path: Path, label: str) -> subprocess.CompletedProcess[str]:
    _append_line(log_path, f"{label}: running {' '.join(cmd)}")
    proc = subprocess.run(
        cmd,
        cwd=str(CURRENT_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.stdout.strip():
        for line in proc.stdout.strip().splitlines():
            _append_line(log_path, f"{label} stdout: {line}")
    if proc.stderr.strip():
        for line in proc.stderr.strip().splitlines():
            _append_line(log_path, f"{label} stderr: {line}")
    _append_line(log_path, f"{label}: exit_code={proc.returncode}")
    return proc


def _run_bounded_command(
    cmd: list[str],
    env: dict[str, str],
    log_path: Path,
    label: str,
    *,
    timeout_s: float,
) -> subprocess.CompletedProcess[str]:
    """Run an auxiliary process with process-group timeout and full reaping."""

    _append_line(log_path, f"{label}: running {' '.join(cmd)} timeout_s={timeout_s:.1f}")
    process = subprocess.Popen(
        cmd,
        cwd=str(CURRENT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=max(0.001, float(timeout_s)))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = process.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = process.communicate()
    returncode = 124 if timed_out else int(process.returncode or 0)
    if stdout.strip():
        for line in stdout.strip().splitlines():
            _append_line(log_path, f"{label} stdout: {line}")
    if stderr.strip():
        for line in stderr.strip().splitlines():
            _append_line(log_path, f"{label} stderr: {line}")
    if timed_out:
        _append_line(log_path, f"{label}: timed out and process group was reaped")
    _append_line(log_path, f"{label}: exit_code={returncode}")
    return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)


def _run_capacity_shadow_catchup_if_needed(
    *,
    env: dict[str, str],
    log_path: Path,
    store=None,
    now_hkt: dt.datetime | None = None,
    timeout_s: float = CAPACITY_SHADOW_CATCHUP_TIMEOUT_S,
) -> bool:
    """Best-effort daily catch-up; never participates in live-control failure handling."""

    try:
        from capacity_shadow.store import CapacityShadowStore

        current = (now_hkt or _now_local()).astimezone(dt.timezone(dt.timedelta(hours=8)))
        shadow_store = store or CapacityShadowStore(DEFAULT_CAPACITY_SHADOW_RUNTIME_DIR)
        if shadow_store.has_effective_date(current.date()):
            return True
        command = [
            sys.executable,
            str(CURRENT_DIR / "run_daily_capacity_shadow.py"),
            "--runtime-dir",
            str(shadow_store.root),
            "--effective-date",
            current.date().isoformat(),
        ]
        result = _run_bounded_command(
            command,
            env,
            log_path,
            "capacity_shadow_catchup",
            timeout_s=timeout_s,
        )
        if result.returncode != 0:
            _append_line(
                log_path,
                "capacity_shadow_catchup: nonfatal failure; live control continues",
            )
            return False
        return True
    except Exception as error:
        _append_line(
            log_path,
            "capacity_shadow_catchup: nonfatal exception "
            f"{type(error).__name__}: {error}",
        )
        return False


def _in_hour_window(now: dt.datetime, start_hour: int, end_hour: int) -> bool:
    hour = now.hour
    start_hour %= 24
    end_hour %= 24
    if start_hour == end_hour:
        return True
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def _failure_risk_payload(
    now: dt.datetime,
    start_hour: int = 6,
    end_hour: int = 10,
) -> dict[str, str]:
    if _in_hour_window(now, start_hour=start_hour, end_hour=end_hour):
        return {
            "risk_level": "high",
            "risk_reason": "early_peak_update_failed",
            "fail_safe_guidance": (
                "Early-peak online update failed; do not rely on the stale recommendation. "
                "Check live BMS and use conservative capacity if load or return water is rising."
            ),
        }
    return {
        "risk_level": "normal",
        "risk_reason": "online_update_failed",
        "fail_safe_guidance": "This email uses the last available recommendation.",
    }


def _build_run_online_failure_payload(
    proc: subprocess.CompletedProcess[str],
    now: dt.datetime | None = None,
    retry_start_hour: int = 6,
    retry_end_hour: int = 10,
) -> dict[str, object]:
    if now is None:
        now = _now_local()
    payload = {
        "ok": False,
        "time_local": now.isoformat(),
        "exit_code": proc.returncode,
        "stderr_tail": (proc.stderr or "")[-4000:],
    }
    payload.update(
        _failure_risk_payload(
            now,
            start_hour=retry_start_hour,
            end_hour=retry_end_hour,
        )
    )
    return payload


def _write_run_online_failure(
    proc: subprocess.CompletedProcess[str],
    retry_start_hour: int = 6,
    retry_end_hour: int = 10,
) -> dict[str, object]:
    DEFAULT_RUN_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = _build_run_online_failure_payload(
        proc,
        retry_start_hour=retry_start_hour,
        retry_end_hour=retry_end_hour,
    )
    DEFAULT_RUN_STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def _clear_run_online_failure() -> None:
    if DEFAULT_RUN_STATUS_PATH.exists():
        DEFAULT_RUN_STATUS_PATH.unlink()


def _load_json_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _load_email_send_state(log_path: Path) -> dict[str, object]:
    state, warning = load_send_state(DEFAULT_CONTROL_EMAIL_SEND_STATE_PATH)
    if warning:
        _append_line(log_path, f"control_email_gate warning: {warning}")
    return state


def _save_email_send_state(
    state: dict[str, object],
    log_path: Path,
) -> bool:
    try:
        save_send_state(DEFAULT_CONTROL_EMAIL_SEND_STATE_PATH, state)
    except OSError as exc:
        _append_line(log_path, f"control_email_gate state save failed: {exc}")
        return False
    return True


def run_cycle(args: argparse.Namespace, log_path: Path) -> bool:
    env = _build_env(args)

    run_online_cmd = [sys.executable, str(CURRENT_DIR / "run_online.py")]
    if args.enable_publish:
        raise ValueError("Equipment publishing disabled")
    run_online_cmd.append("--disable-publish")
    run_online_cmd.append("--disable-simulate-test-publish")

    retry_now = _now_local()
    retry_enabled = _in_hour_window(
        retry_now,
        start_hour=args.failure_retry_start_hour,
        end_hour=args.failure_retry_end_hour,
    )
    extra_retries = max(0, int(args.failure_retry_count)) if retry_enabled else 0
    run_proc = _run_command(run_online_cmd, env, log_path, "run_online")
    for retry_idx in range(extra_retries):
        if run_proc.returncode == 0:
            break
        _append_line(
            log_path,
            "run_online failed inside high-risk retry window; "
            f"retry {retry_idx + 1}/{extra_retries} after {args.failure_retry_delay_s:.1f}s",
        )
        if args.failure_retry_delay_s > 0:
            time.sleep(args.failure_retry_delay_s)
        run_proc = _run_command(run_online_cmd, env, log_path, f"run_online_retry_{retry_idx + 1}")

    if run_proc.returncode != 0:
        failure_payload = _write_run_online_failure(
            run_proc,
            retry_start_hour=args.failure_retry_start_hour,
            retry_end_hour=args.failure_retry_end_hour,
        )
        _append_line(log_path, "cycle: run_online failed")
        if args.disable_email:
            return False

        try:
            send_state = _load_email_send_state(log_path)
            failure_signature = build_failure_signature(failure_payload)
            failure_decision = failure_email_decision(send_state, failure_signature)
        except (OSError, ValueError, TypeError) as exc:
            _append_line(log_path, f"control_email_gate error: {exc}")
            return False

        _append_line(log_path, f"control_email_gate: {failure_decision}")
        if failure_decision == "failure_incident_already_notified":
            return False

        email_cmd = [sys.executable, str(CURRENT_DIR / "email_recommendation.py")]
        if args.email_dry_run:
            email_cmd.append("--dry-run")
        email_proc = _run_command(email_cmd, env, log_path, "email_recommendation")
        if email_proc.returncode != 0:
            _append_line(log_path, "cycle: email step failed after run_online failure")
            return False
        if not args.email_dry_run:
            notified_state = mark_failure_email_sent(
                send_state,
                failure_signature,
                _now_local().isoformat(),
            )
            if not _save_email_send_state(notified_state, log_path):
                return False
        _append_line(log_path, "cycle: fallback email sent using last available recommendation")
        return False

    _clear_run_online_failure()

    # Live recommendation/publish always completes before any optional shadow catch-up.
    _run_capacity_shadow_catchup_if_needed(env=env, log_path=log_path)

    if args.disable_email:
        _append_line(log_path, "cycle: email disabled")
        return True

    email_ok = True
    try:
        send_state = _load_email_send_state(log_path)
        control_payload = _load_json_object(DEFAULT_LAST_COMMAND_PATH)
        control_signature = build_control_signature(control_payload)
        email_decision = control_email_decision(send_state, control_signature)
    except (OSError, ValueError, TypeError) as exc:
        _append_line(log_path, f"control_email_gate error: {exc}")
        email_ok = False
    else:
        _append_line(log_path, f"control_email_gate: {email_decision}")
        if email_decision == "initialize_without_email":
            if not args.email_dry_run:
                initialized_state = initialize_control_signature(send_state, control_signature)
                email_ok = _save_email_send_state(initialized_state, log_path)
        elif email_decision == "control_signature_unchanged":
            if send_state.get("active_failure_signature") is not None and not args.email_dry_run:
                recovered_state = clear_failure_incident(send_state)
                email_ok = _save_email_send_state(recovered_state, log_path)
        else:
            email_cmd = [sys.executable, str(CURRENT_DIR / "email_recommendation.py")]
            if args.email_dry_run:
                email_cmd.append("--dry-run")
            email_proc = _run_command(email_cmd, env, log_path, "email_recommendation")
            if email_proc.returncode != 0:
                _append_line(log_path, "cycle: email step failed")
                email_ok = False
            elif not args.email_dry_run:
                sent_state = mark_control_email_sent(
                    send_state,
                    control_signature,
                    _now_local().isoformat(),
                )
                email_ok = _save_email_send_state(sent_state, log_path)

    forecast_24h_ok = True
    if not args.disable_24h_email:
        forecast_24h_cmd = [sys.executable, str(CURRENT_DIR / "email_24h_load_forecast.py")]
        if args.email_dry_run:
            forecast_24h_cmd.append("--dry-run")
        forecast_24h_proc = _run_command(forecast_24h_cmd, env, log_path, "email_24h_load_forecast")
        if forecast_24h_proc.returncode != 0:
            _append_line(log_path, "cycle: 24h load forecast email step failed")
            forecast_24h_ok = False

    simulate_test_cmd = [sys.executable, str(CURRENT_DIR / "publish_simulate_test.py")]
    simulate_test_cmd.append("--dry-run")
    simulate_test_proc = _run_command(simulate_test_cmd, env, log_path, "simulate_test_publish")
    if simulate_test_proc.returncode != 0:
        _append_line(log_path, "cycle: simulate test publish step failed")
        return False

    return email_ok and forecast_24h_ok


def _seconds_until_next_scheduled_run() -> float:
    now = _now_local()
    this_hour_run = now.replace(minute=SCHEDULE_MINUTE, second=0, microsecond=0)
    if now < this_hour_run:
        next_run = this_hour_run
    else:
        next_run = this_hour_run + dt.timedelta(hours=1)
    return max(0.0, (next_run - now).total_seconds())


def main() -> None:
    args = build_parser().parse_args()
    log_path = Path(args.log_path)
    _append_line(
        log_path,
        "hourly runner started "
        f"(run_now={args.run_now}, disable_email={args.disable_email}, "
        f"disable_24h_email={args.disable_24h_email}, "
        f"enable_publish={args.enable_publish}, email_dry_run={args.email_dry_run}, "
        f"from_email={args.from_email}, to_email={args.to_email}, "
        f"forecast_24h_to_email={args.forecast_24h_to_email})",
    )

    if args.run_now:
        run_cycle(args, log_path)
        if args.once:
            _append_line(log_path, "hourly runner finished (once mode)")
            return

    while True:
        sleep_s = _seconds_until_next_scheduled_run()
        wake_time = _now_local() + dt.timedelta(seconds=sleep_s)
        _append_line(
            log_path,
            f"sleeping {sleep_s:.1f}s until {wake_time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        )
        time.sleep(sleep_s)
        run_cycle(args, log_path)
        if args.once:
            _append_line(log_path, "hourly runner finished (once mode)")
            return


if __name__ == "__main__":
    main()
