#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable


CURRENT_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = CURRENT_DIR / "runtime"
DEFAULT_ACL_RUNTIME_DIR = RUNTIME_DIR / "acl"
DEFAULT_LOG_PATH = RUNTIME_DIR / "acl_shadow_scheduler.log"
DEFAULT_OBSIDIAN_DIR = str(Path(__file__).resolve().parent / "runtime" / "obsidian")


CommandRunner = Callable[[list[str], dict[str, str], Path, str], int]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Hotel ICON ACL shadow automation safely outside live control.")
    parser.add_argument("--once", action="store_true", help="Run one ACL scheduler cycle and exit.")
    parser.add_argument("--run-now", action="store_true", help="Run immediately before sleeping.")
    parser.add_argument("--interval-minutes", type=int, default=24 * 60, help="Loop interval for scheduler mode.")
    parser.add_argument("--log-path", default=str(DEFAULT_LOG_PATH))
    parser.add_argument("--obsidian-dir", default=DEFAULT_OBSIDIAN_DIR)
    parser.add_argument("--runtime-dir", default=str(DEFAULT_ACL_RUNTIME_DIR))
    parser.add_argument("--selected-windows", default=str(DEFAULT_ACL_RUNTIME_DIR / "selected_windows.csv"))
    parser.add_argument("--recommendation-history", default=str(RUNTIME_DIR / "recommendation_history.jsonl"))
    parser.add_argument("--forecast-history", default=str(RUNTIME_DIR / "load_forecast_24h_history.jsonl"))
    parser.add_argument("--python-executable", default=sys.executable)
    parser.add_argument("--conda-executable", default="conda")
    parser.add_argument("--conda-env", default="hotel-icon")
    parser.add_argument(
        "--enable-online-candidate",
        action="store_true",
        help="Allow O-ACL selected-window 24h candidate training after readiness. Always shadow-only.",
    )
    parser.add_argument(
        "--enable-historical-candidate",
        action="store_true",
        help="Allow scheduled H-ACL candidate retraining. Always runs with --no-activate.",
    )
    parser.add_argument(
        "--historical-candidate-cadence",
        choices=["daily", "weekly", "monthly"],
        default="weekly",
        help="Cadence for H-ACL candidate retraining when enabled.",
    )
    parser.add_argument("--historical-candidate-day", type=int, default=1)
    parser.add_argument(
        "--historical-candidate-weekday",
        type=int,
        default=0,
        help="Weekday for weekly H-ACL retraining, Monday=0.",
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


def _run_command(cmd: list[str], env: dict[str, str], log_path: Path, label: str) -> int:
    _append_line(log_path, f"{label}: running {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(CURRENT_DIR), env=env, capture_output=True, text=True)
    if proc.stdout.strip():
        for line in proc.stdout.strip().splitlines():
            _append_line(log_path, f"{label} stdout: {line}")
    if proc.stderr.strip():
        for line in proc.stderr.strip().splitlines():
            _append_line(log_path, f"{label} stderr: {line}")
    _append_line(log_path, f"{label}: exit_code={proc.returncode}")
    return int(proc.returncode)


def is_monthly_historical_due(now: dt.datetime, day: int = 1) -> bool:
    safe_day = min(max(int(day), 1), 28)
    return int(now.day) == safe_day


def is_historical_candidate_due(
    now: dt.datetime,
    *,
    cadence: str = "weekly",
    day: int = 1,
    weekday: int = 0,
) -> bool:
    if cadence == "daily":
        return True
    if cadence == "monthly":
        return is_monthly_historical_due(now, day=day)
    safe_weekday = min(max(int(weekday), 0), 6)
    return int(now.weekday()) == safe_weekday


def build_cycle_commands(args: argparse.Namespace, now: dt.datetime) -> list[tuple[str, list[str]]]:
    runtime_dir = str(args.runtime_dir)
    commands: list[tuple[str, list[str]]] = [
        (
            "acl_shadow",
            [
                str(args.python_executable),
                "acl/acl_runner.py",
                "--mode",
                "shadow",
                "--once",
                "--write-dual-track",
                "--runtime-dir",
                runtime_dir,
                "--recommendation-history",
                str(args.recommendation_history),
                "--forecast-history",
                str(args.forecast_history),
                "--obsidian-dir",
                str(args.obsidian_dir),
            ],
        ),
        (
            "o_acl_15min_cooling_load_builder",
            [
                str(args.python_executable),
                "acl/cooling_load_history.py",
                "--selected-windows",
                str(args.selected_windows),
                "--output-dir",
                str(Path(runtime_dir) / "online"),
            ],
        ),
        (
            "o_acl_readiness_audit",
            [
                str(args.python_executable),
                "acl/online_candidate_update.py",
                "--selected-windows",
                str(args.selected_windows),
                "--recommendation-history",
                str(args.recommendation_history),
                "--cooling-load-history",
                str(Path(runtime_dir) / "online" / "o_acl_15min_cooling_load_history.csv"),
                "--output-dir",
                str(Path(runtime_dir) / "online"),
            ],
        ),
    ]
    recent_actual_start = (now.astimezone(dt.timezone.utc) - dt.timedelta(hours=48)).isoformat()
    recent_actual_end = now.astimezone(dt.timezone.utc).isoformat()
    commands.insert(
        2,
        (
            "benchmark_15min_actual_refresh",
            [
                str(args.python_executable),
                "acl/cooling_load_history.py",
                "--start-utc",
                recent_actual_start,
                "--end-utc",
                recent_actual_end,
                "--append-existing",
                "--output-dir",
                str(Path(runtime_dir) / "online"),
            ],
        ),
    )
    if bool(getattr(args, "enable_online_candidate", False)):
        commands.append(
            (
                "o_acl_candidate_training",
                [
                    str(args.conda_executable),
                    "run",
                    "-n",
                    str(args.conda_env),
                    "python",
                    "acl/o_acl_trainer.py",
                    "--selected-windows",
                    str(args.selected_windows),
                    "--cooling-load-history",
                    str(Path(runtime_dir) / "online" / "o_acl_15min_cooling_load_history.csv"),
                    "--recommendation-history",
                    str(args.recommendation_history),
                    "--output-dir",
                    str(Path(runtime_dir) / "online"),
                ],
            )
        )

    if bool(args.enable_historical_candidate) and is_historical_candidate_due(
        now,
        cadence=str(getattr(args, "historical_candidate_cadence", "weekly")),
        day=int(args.historical_candidate_day),
        weekday=int(getattr(args, "historical_candidate_weekday", 0)),
    ):
        historical_dir = Path(runtime_dir) / "historical"
        empty_local = historical_dir / "empty_local_history.csv"
        commands.append(
            (
                "h_acl_historical_candidate",
                [
                    str(args.conda_executable),
                    "run",
                    "-n",
                    str(args.conda_env),
                    "python",
                    "train_load_models.py",
                    "--local-csv",
                    str(empty_local),
                    "--local-load-col",
                    "PSYB4CHPCHDWCLD",
                    "--require-influx",
                    "--influx-days",
                    "63",
                    "--no-activate",
                    "--model-1h-output",
                    str(historical_dir / "H_ACL_XGB_1h_4pts_candidate.pkl"),
                    "--model-24h-output",
                    str(historical_dir / "H_ACL_XGB_24h_96pts_candidate.pkl"),
                    "--report-output",
                    str(historical_dir / "h_acl_candidate_training_report.json"),
                ],
            )
        )
        commands.append(
            (
                "hybrid_acl_candidate",
                [
                    str(args.conda_executable),
                    "run",
                    "-n",
                    str(args.conda_env),
                    "python",
                    "acl/hybrid_acl_trainer.py",
                    "--selected-windows",
                    str(args.selected_windows),
                    "--cooling-load-history",
                    str(Path(runtime_dir) / "online" / "o_acl_15min_cooling_load_history.csv"),
                    "--output-dir",
                    str(Path(runtime_dir) / "hybrid"),
                    "--influx-days",
                    "63",
                    "--active-target-share",
                    "0.25",
                ],
            )
        )
        commands.append(
            (
                "all_history_acl_candidate",
                [
                    str(args.conda_executable),
                    "run",
                    "-n",
                    str(args.conda_env),
                    "python",
                    "acl/all_history_trainer.py",
                    "--cutoff-utc",
                    now.astimezone(dt.timezone.utc).isoformat(),
                    "--output-dir",
                    str(Path(runtime_dir) / "all_history"),
                    "--influx-days",
                    "3650",
                    "--use-influx-cache",
                    "--refresh-influx-cache",
                    "--influx-cache-dir",
                    str(Path(runtime_dir) / "all_history" / "influx_cache" / "load_15min"),
                    "--chunk-days",
                    "7",
                ],
            )
        )
    commands.append(
        (
            "model_benchmark",
            [
                str(args.conda_executable),
                "run",
                "-n",
                str(args.conda_env),
                "python",
                "acl/model_benchmark.py",
                "--forecast-history",
                str(args.forecast_history),
                "--actual-history",
                str(args.recommendation_history),
                "--actual-15min-history",
                str(Path(runtime_dir) / "online" / "o_acl_15min_cooling_load_history.csv"),
                "--output-dir",
                str(Path(runtime_dir) / "model_benchmark"),
                "--acl-runtime-dir",
                runtime_dir,
            ],
        )
    )
    return commands


def ensure_historical_seed_files(runtime_dir: str | Path) -> None:
    historical_dir = Path(runtime_dir) / "historical"
    historical_dir.mkdir(parents=True, exist_ok=True)
    empty_local = historical_dir / "empty_local_history.csv"
    if not empty_local.exists():
        empty_local.write_text("Date,Time,PSYB4CHPCHDWCLD\n", encoding="utf-8")


def run_cycle(args: argparse.Namespace, log_path: Path, command_runner: CommandRunner = _run_command) -> bool:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / ".mplconfig"))
    ensure_historical_seed_files(args.runtime_dir)
    commands = build_cycle_commands(args, now=_now_local())
    ok = True
    for label, cmd in commands:
        python = env.get("HOTELICON_ACL_LOCAL_PYTHON")
        if python and cmd[1:3] == ["run", "-n"] and cmd[4:5] == ["python"]:
            cmd = [python, *cmd[5:]]
        code = command_runner(cmd, env, log_path, label)
        if code != 0:
            ok = False
            _append_line(log_path, f"cycle: {label} failed")
    _append_line(log_path, f"cycle: completed ok={ok}")
    return ok


def main() -> None:
    args = build_parser().parse_args()
    if args.interval_minutes <= 0:
        raise ValueError("--interval-minutes must be > 0")
    log_path = Path(args.log_path)
    _append_line(
        log_path,
        "acl scheduler started "
        f"(run_now={args.run_now}, once={args.once}, interval={args.interval_minutes} min, "
        f"historical_candidate={args.enable_historical_candidate}, "
        f"online_candidate={args.enable_online_candidate}, "
        f"historical_candidate_cadence={args.historical_candidate_cadence}, "
        f"historical_candidate_weekday={args.historical_candidate_weekday}, "
        f"obsidian_dir={args.obsidian_dir})",
    )
    should_run = args.run_now or args.once
    while True:
        if should_run:
            run_cycle(args, log_path)
            if args.once:
                _append_line(log_path, "acl scheduler finished (once mode)")
                return
        sleep_s = max(1, int(args.interval_minutes)) * 60
        wake_time = _now_local() + dt.timedelta(seconds=sleep_s)
        _append_line(log_path, f"sleeping {sleep_s:.1f}s until {wake_time.strftime('%Y-%m-%d %H:%M:%S %Z')}")
        time.sleep(sleep_s)
        should_run = True


if __name__ == "__main__":
    main()
