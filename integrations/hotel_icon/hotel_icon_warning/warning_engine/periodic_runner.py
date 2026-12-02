from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

WARNING_ROOT = Path(__file__).resolve().parents[1]
if str(WARNING_ROOT) not in sys.path:
    # 支持从 Spyder 直接运行；Spyder 不一定会自动把 warning/ 加进 sys.path。
    sys.path.insert(0, str(WARNING_ROOT))

from warning_engine.run_check import DEFAULT_CONFIG_JSON, resolve_send_enabled, resolve_state_json


def build_sleep_seconds(*, now_ts: float, interval_minutes: int) -> float:
    interval_s = max(1, int(interval_minutes)) * 60
    next_ts = ((int(now_ts) // interval_s) + 1) * interval_s
    return max(0.0, next_ts - now_ts)


def sleep_until_next_interval(interval_minutes: int) -> None:
    time.sleep(build_sleep_seconds(now_ts=time.time(), interval_minutes=interval_minutes))


DEFAULT_LOG_PATH = WARNING_ROOT / "runtime" / "warning_engine_periodic_runner.log"
RUN_CHECK_PATH = Path(__file__).resolve().with_name("run_check.py")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Periodically run generic warning-engine checks.")
    parser.add_argument("--interval-minutes", type=int, default=5)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--skip-initial-run", action="store_true")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config-json", default=str(DEFAULT_CONFIG_JSON))
    parser.add_argument("--state-json")
    parser.add_argument("--log-path", default=str(DEFAULT_LOG_PATH))
    parser.add_argument("--influx-token")
    parser.add_argument("--point-history-csv")
    return parser


def run_cycle(args: argparse.Namespace, log_path: Path) -> bool:
    env = os.environ.copy()
    # periodic runner 会开子进程跑单次检查脚本，所以显式传入 package 根目录。
    env["PYTHONPATH"] = str(WARNING_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    send_enabled = resolve_send_enabled(cli_send=args.send, config_json=args.config_json, dry_run=args.dry_run)
    state_json = resolve_state_json(cli_state_json=args.state_json, config_json=args.config_json)
    cmd = [
        sys.executable,
        str(RUN_CHECK_PATH),
        "--config-json",
        # 子进程的 cwd 是 warning/，所以这里传绝对路径，避免相对路径找错。
        str(Path(args.config_json).resolve()),
        "--state-json",
        str(state_json),
    ]
    if args.influx_token:
        cmd.extend(["--influx-token", args.influx_token])
    if args.point_history_csv:
        cmd.extend(["--point-history-csv", str(Path(args.point_history_csv).resolve())])
    if send_enabled:
        cmd.append("--send")
    if args.dry_run:
        cmd.append("--dry-run")
    proc = _run_command(cmd, env, log_path)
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
    send_enabled = resolve_send_enabled(cli_send=args.send, config_json=args.config_json, dry_run=args.dry_run)
    _append_line(log_path, f"runner: started (interval={args.interval_minutes} min, send={send_enabled})")

    should_run_now = not args.skip_initial_run
    while True:
        if should_run_now:
            run_cycle(args, log_path)
            if args.once:
                _append_line(log_path, "runner: once mode finished")
                return
        sleep_s = build_sleep_seconds(now_ts=time.time(), interval_minutes=args.interval_minutes)
        wake_time = _now_local() + dt.timedelta(seconds=sleep_s)
        _append_line(log_path, f"runner: sleeping {sleep_s:.1f}s until {wake_time:%Y-%m-%d %H:%M:%S %Z}")
        time.sleep(sleep_s)
        should_run_now = True


def _run_command(cmd: list[str], env: dict[str, str], log_path: Path) -> subprocess.CompletedProcess[str]:
    _append_line(log_path, f"warning_check: running {' '.join(cmd)}")
    proc = subprocess.run(
        cmd,
        cwd=str(WARNING_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.stdout.strip():
        for line in proc.stdout.strip().splitlines():
            _append_line(log_path, f"warning_check stdout: {line}")
    if proc.stderr.strip():
        for line in proc.stderr.strip().splitlines():
            _append_line(log_path, f"warning_check stderr: {line}")
    _append_line(log_path, f"warning_check: exit_code={proc.returncode}")
    return proc


def _append_line(log_path: Path, message: str) -> None:
    timestamp = _now_local().strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()


if __name__ == "__main__":
    main()
