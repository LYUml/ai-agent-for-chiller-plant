#!/usr/bin/env python3
from __future__ import annotations

import argparse
import plistlib
import subprocess
import sys
from pathlib import Path

from control_online_recommend_email.daily_savings.launchd_agent import (
    LABEL,
    WRAPPER_NAME,
    build_launch_agent_plist,
    build_wrapper_script,
)


PROJECT_DIR = Path(__file__).resolve().parents[1]
SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "HotelIconDailySavings"
LOG_DIR = Path.home() / "Library" / "Logs" / "HotelIconDailySavings"
PREVIEW = PROJECT_DIR / "control_online_recommend_email" / "runtime" / "daily_savings" / f"{LABEL}.plist"
INSTALLED = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def resolve_paths(install: bool, project_dir: Path = PROJECT_DIR, home_dir: Path | None = None) -> tuple[Path, Path, Path]:
    home = Path(home_dir) if home_dir is not None else Path.home()
    if install:
        return (
            home / "Library" / "LaunchAgents" / f"{LABEL}.plist",
            home / "Library" / "Application Support" / "HotelIconDailySavings",
            home / "Library" / "Logs" / "HotelIconDailySavings",
        )
    runtime = Path(project_dir) / "control_online_recommend_email" / "runtime" / "daily_savings"
    return runtime / f"{LABEL}.plist", runtime / "launchd-support", runtime / "logs"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Preview or install the Hotel ICON daily savings email LaunchAgent.")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--load", action="store_true")
    default_python = Path(sys.executable)
    parser.add_argument("--python-executable", default=str(default_python if default_python.is_file() else Path(sys.executable)))
    parser.add_argument("--hour", type=int, default=8)
    parser.add_argument("--minute", type=int, default=0)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    plist_path, support_dir, log_dir = resolve_paths(args.install)
    wrapper_path = support_dir / WRAPPER_NAME
    wrapper_path.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    wrapper_path.write_text(build_wrapper_script(PROJECT_DIR, args.python_executable), encoding="utf-8")
    wrapper_path.chmod(0o755)
    payload = build_launch_agent_plist(PROJECT_DIR, support_dir, log_dir, hour=args.hour, minute=args.minute)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with plist_path.open("wb") as handle:
        plistlib.dump(payload, handle, sort_keys=False)
    if args.load:
        if not args.install:
            raise ValueError("--load requires --install")
        domain = f"gui/{subprocess.check_output(['id', '-u'], text=True).strip()}"
        subprocess.run(["launchctl", "bootout", domain, str(plist_path)], check=False, capture_output=True)
        subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=True)
    print({"plist_path": str(plist_path), "wrapper_path": str(wrapper_path), "installed": args.install, "loaded": args.load})


if __name__ == "__main__":
    main()
