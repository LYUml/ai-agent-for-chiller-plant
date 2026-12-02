#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path


CURRENT_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = CURRENT_DIR / "runtime"
DEFAULT_LOG_PATH = RUNTIME_DIR / "periodic_runner.log"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Periodically run online recommendation and email delivery."
    )
    parser.add_argument("--interval-minutes", type=int, default=60)
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    parser.add_argument(
        "--skip-initial-run",
        action="store_true",
        help="Wait until the next aligned interval instead of running immediately",
    )
    parser.add_argument(
        "--enable-email",
        action="store_true",
        help="Send the latest recommendation email after each successful online run",
    )
    parser.add_argument(
        "--disable-24h-email",
        action="store_true",
        help="When email is enabled, skip the separate 24h load forecast email",
    )
    parser.add_argument(
        "--enable-publish",
        action="store_true",
        help="Allow run_online.py to publish live control commands",
    )
    parser.add_argument(
        "--email-dry-run",
        action="store_true",
        help="Generate the email but do not send it",
    )
    parser.add_argument("--log-path", default=str(DEFAULT_LOG_PATH))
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


def _run_command(cmd: list[str], env: dict[str, str], log_path: Path, label: str) -> int:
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
    return proc.returncode


def _sleep_seconds_to_next_interval(interval_minutes: int) -> float:
    interval_s = max(1, interval_minutes) * 60
    now_ts = time.time()
    next_ts = ((int(now_ts) // interval_s) + 1) * interval_s
    return max(0.0, next_ts - now_ts)


def run_cycle(args: argparse.Namespace, log_path: Path) -> None:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / ".mplconfig"))

    run_online_cmd = [sys.executable, str(CURRENT_DIR / "run_online.py")]
    if not args.enable_publish:
        run_online_cmd.append("--disable-publish")
    run_code = _run_command(run_online_cmd, env, log_path, "run_online")
    if run_code != 0:
        _append_line(log_path, "cycle: run_online failed, skip email for this cycle")
        return

    if not args.enable_email:
        _append_line(log_path, "cycle: email disabled")
        return

    email_cmd = [sys.executable, str(CURRENT_DIR / "email_recommendation.py")]
    if args.email_dry_run:
        email_cmd.append("--dry-run")
    email_code = _run_command(email_cmd, env, log_path, "email_recommendation")
    if email_code != 0:
        _append_line(log_path, "cycle: email step failed")

    if not args.disable_24h_email:
        forecast_24h_cmd = [sys.executable, str(CURRENT_DIR / "email_24h_load_forecast.py")]
        if args.email_dry_run:
            forecast_24h_cmd.append("--dry-run")
        forecast_24h_code = _run_command(forecast_24h_cmd, env, log_path, "email_24h_load_forecast")
        if forecast_24h_code != 0:
            _append_line(log_path, "cycle: 24h load forecast email step failed")


def main() -> None:
    args = build_parser().parse_args()
    if args.interval_minutes <= 0:
        raise ValueError("--interval-minutes must be > 0")

    log_path = Path(args.log_path)
    _append_line(
        log_path,
        "runner: started "
        f"(interval={args.interval_minutes} min, email={args.enable_email}, "
        f"publish={args.enable_publish}, email_dry_run={args.email_dry_run}, "
        f"disable_24h_email={args.disable_24h_email})",
    )

    should_run_now = not args.skip_initial_run
    while True:
        if should_run_now:
            run_cycle(args, log_path)
            if args.once:
                _append_line(log_path, "runner: once mode finished")
                return

        sleep_s = _sleep_seconds_to_next_interval(args.interval_minutes)
        wake_time = _now_local() + dt.timedelta(seconds=sleep_s)
        _append_line(
            log_path,
            f"runner: sleeping {sleep_s:.1f}s until {wake_time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        )
        time.sleep(sleep_s)
        should_run_now = True


if __name__ == "__main__":
    main()
