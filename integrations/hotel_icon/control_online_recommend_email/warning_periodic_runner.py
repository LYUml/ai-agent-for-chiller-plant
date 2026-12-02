#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

from warning.run_warning_check import load_warning_config, resolve_send_enabled, resolve_state_json


CURRENT_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = CURRENT_DIR / "runtime"
WARNING_CHECK_PATH = CURRENT_DIR / "warning" / "run_warning_check.py"
DEFAULT_LOG_PATH = RUNTIME_DIR / "warning_periodic_runner.log"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Periodically run Hotel ICON warning checks.")
    parser.add_argument("--interval-minutes", type=int, default=5)
    parser.add_argument("--once", action="store_true", help="Run one warning check cycle and exit.")
    parser.add_argument(
        "--skip-initial-run",
        action="store_true",
        help="Wait until the next aligned interval instead of running immediately.",
    )
    parser.add_argument("--send", action="store_true", help="Send warning email instead of dry-run printing.")
    parser.add_argument("--log-path", default=str(DEFAULT_LOG_PATH))
    parser.add_argument("--config-json", default=str(CURRENT_DIR / "warning" / "default_config.json"))
    parser.add_argument("--state-json")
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


def _sleep_seconds_to_next_interval(interval_minutes: int) -> float:
    interval_s = max(1, int(interval_minutes)) * 60
    now_ts = time.time()
    next_ts = ((int(now_ts) // interval_s) + 1) * interval_s
    return max(0.0, next_ts - now_ts)


def run_cycle(args: argparse.Namespace, log_path: Path) -> bool:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / ".mplconfig"))
    config = load_warning_config(args.config_json)
    send_enabled = resolve_send_enabled(cli_send=args.send, config=config)
    state_json = resolve_state_json(cli_state_json=args.state_json, config=config)

    cmd = [
        sys.executable,
        str(WARNING_CHECK_PATH),
        "--config-json",
        str(args.config_json),
        "--state-json",
        str(state_json),
    ]
    if send_enabled:
        cmd.append("--send")

    proc = _run_command(cmd, env, log_path, "warning_check")
    if proc.returncode != 0:
        _append_line(log_path, "cycle: warning_check failed")
        return False
    _append_line(log_path, "cycle: warning_check completed")
    return True


def main() -> None:
    args = build_parser().parse_args()
    if args.interval_minutes <= 0:
        raise ValueError("--interval-minutes must be > 0")

    log_path = Path(args.log_path)
    config = load_warning_config(args.config_json)
    send_enabled = resolve_send_enabled(cli_send=args.send, config=config)
    _append_line(
        log_path,
        f"runner: started (interval={args.interval_minutes} min, send={send_enabled})",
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
