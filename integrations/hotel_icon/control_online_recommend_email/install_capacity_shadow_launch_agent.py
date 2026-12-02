#!/usr/bin/env python3
"""Safely print or install the daily capacity-shadow LaunchAgent plist."""

from __future__ import annotations

import sys
import argparse
import os
import plistlib
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable


PROJECT_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = PROJECT_DIR / "control_online_recommend_email"
LABEL = "com.hotel-icon.capacity-shadow-daily"
DEFAULT_PYTHON = sys.executable
DEFAULT_RUNTIME_DIR = PACKAGE_DIR / "runtime" / "capacity_shadow"
DEFAULT_FIELD_LOG = PROJECT_DIR / "control_effect_analysis" / "control_period_log.xlsx"
DEFAULT_ONLINE_CONFIG = PACKAGE_DIR / "runtime" / "online_config.json"
DEFAULT_INSTALL_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
TOKEN_ENV_NAME = "HOTELICON_INFLUX_TOKEN"


def build_launch_agent_plist(
    project_dir: Path = PROJECT_DIR,
    runtime_dir: Path = DEFAULT_RUNTIME_DIR,
    field_log_path: Path = DEFAULT_FIELD_LOG,
    online_config_path: Path = DEFAULT_ONLINE_CONFIG,
) -> dict[str, Any]:
    project = Path(project_dir).expanduser().resolve()
    runtime = Path(runtime_dir).expanduser().resolve()
    field_log = Path(field_log_path).expanduser().resolve()
    online_config = Path(online_config_path).expanduser().resolve()
    entrypoint = project / "control_online_recommend_email" / "run_daily_capacity_shadow.py"
    return {
        "Label": LABEL,
        "ProgramArguments": [
            DEFAULT_PYTHON,
            str(entrypoint),
            "--runtime-dir",
            str(runtime),
            "--field-log",
            str(field_log),
            "--online-config",
            str(online_config),
        ],
        "WorkingDirectory": "/",
        "StartCalendarInterval": {"Hour": 0, "Minute": 0},
        "RunAtLoad": True,
        "StandardOutPath": str(runtime / "logs" / "capacity_shadow.stdout.log"),
        "StandardErrorPath": str(runtime / "logs" / "capacity_shadow.stderr.log"),
        "EnvironmentVariables": {
            "PYTHONPATH": str(project),
            "PYTHONUNBUFFERED": "1",
            "HOTELICON_ONLINE_CONFIG_JSON": str(online_config),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Print or install the capacity shadow LaunchAgent.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--print-only", action="store_true", help="Print plist XML; write nothing")
    mode.add_argument("--install", action="store_true", help="Write the plist to the install path")
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME_DIR))
    parser.add_argument("--field-log", default=str(DEFAULT_FIELD_LOG))
    parser.add_argument("--online-config", default=str(DEFAULT_ONLINE_CONFIG))
    parser.add_argument("--install-path", default=str(DEFAULT_INSTALL_PATH))
    return parser


def launchd_token_available(timeout_seconds: int = 5) -> bool:
    """Check the launchd bootstrap environment without printing the secret."""
    try:
        completed = subprocess.run(
            ["/bin/launchctl", "getenv", TOKEN_ENV_NAME],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and bool(completed.stdout.strip())


def preflight_install(
    python_path: Path,
    entrypoint: Path,
    *,
    token_probe: Callable[[], bool] = launchd_token_available,
) -> None:
    python = Path(python_path)
    script = Path(entrypoint)
    if not python.is_file() or not os.access(python, os.X_OK):
        raise RuntimeError(f"capacity shadow interpreter is missing or not executable: {python}")
    if not script.is_file():
        raise RuntimeError(f"capacity shadow entrypoint is missing: {script}")
    if not token_probe():
        raise RuntimeError(
            "launchd HOTELICON_INFLUX_TOKEN is unavailable; use --print-only until a secure "
            "launchd token path is configured"
        )


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_plist_atomic(path: Path, encoded: bytes) -> None:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        _fsync_directory(target.parent)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_launch_agent_plist(
        PROJECT_DIR,
        Path(args.runtime_dir),
        Path(args.field_log),
        Path(args.online_config),
    )
    encoded = plistlib.dumps(payload, sort_keys=False)
    if not args.install:
        print(encoded.decode("utf-8"), end="")
        return 0

    install_path = Path(args.install_path).expanduser()
    entrypoint = PROJECT_DIR / "control_online_recommend_email" / "run_daily_capacity_shadow.py"
    preflight_install(Path(DEFAULT_PYTHON), entrypoint)
    log_dir = Path(args.runtime_dir).expanduser() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    write_plist_atomic(install_path, encoded)
    print(str(install_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
