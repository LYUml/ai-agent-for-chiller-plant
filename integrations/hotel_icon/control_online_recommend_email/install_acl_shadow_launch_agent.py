#!/usr/bin/env python3
from __future__ import annotations

import argparse
import plistlib
import subprocess
import sys
from pathlib import Path

from acl.launchd_agent import (
    DEFAULT_LABEL,
    DEFAULT_WRAPPER_NAME,
    build_launch_agent_plist,
    build_launch_agent_wrapper_script,
    write_launch_agent_wrapper_script,
)


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OBSIDIAN_DIR = str(Path(__file__).resolve().parent / "runtime" / "obsidian")
DEFAULT_PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{DEFAULT_LABEL}.plist"
DEFAULT_PREVIEW_PATH = PROJECT_DIR / "control_online_recommend_email" / "runtime" / "acl" / f"{DEFAULT_LABEL}.plist"
DEFAULT_LAUNCHD_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "HotelIconACL"
DEFAULT_LAUNCHD_LOG_DIR = Path.home() / "Library" / "Logs" / "HotelIconACL"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install Hotel ICON ACL shadow LaunchAgent.")
    parser.add_argument("--install", action="store_true", help="Write to ~/Library/LaunchAgents instead of runtime preview.")
    parser.add_argument("--load", action="store_true", help="Load the LaunchAgent with launchctl after writing it.")
    parser.add_argument("--plist-path", default=None, help="Override plist output path.")
    parser.add_argument("--obsidian-dir", default=DEFAULT_OBSIDIAN_DIR)
    parser.add_argument("--python-executable", default=sys.executable)
    parser.add_argument("--conda-executable", default="conda")
    parser.add_argument("--launchd-support-dir", default=str(DEFAULT_LAUNCHD_SUPPORT_DIR))
    parser.add_argument("--launchd-log-dir", default=str(DEFAULT_LAUNCHD_LOG_DIR))
    parser.add_argument("--hour", type=int, default=3)
    parser.add_argument("--minute", type=int, default=10)
    parser.add_argument("--historical-candidate-cadence", choices=["daily", "weekly", "monthly"], default="weekly")
    parser.add_argument("--historical-candidate-day", type=int, default=1)
    parser.add_argument("--historical-candidate-weekday", type=int, default=0)
    parser.add_argument("--disable-historical-candidate", action="store_true")
    parser.add_argument(
        "--disable-online-candidate",
        action="store_true",
        help="Do not add scheduler O-ACL selected-window candidate training. Default is enabled and shadow-only.",
    )
    return parser


def write_plist(plist_path: Path, payload: dict) -> None:
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with plist_path.open("wb") as handle:
        plistlib.dump(payload, handle, sort_keys=False)


def load_launch_agent(plist_path: Path) -> None:
    domain = f"gui/{subprocess.check_output(['id', '-u'], text=True).strip()}"
    subprocess.run(["launchctl", "bootout", domain, str(plist_path)], check=False, capture_output=True, text=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=True)


def main() -> None:
    args = build_parser().parse_args()
    plist_path = Path(args.plist_path) if args.plist_path else (DEFAULT_PLIST_PATH if args.install else DEFAULT_PREVIEW_PATH)
    launchd_support_dir = Path(args.launchd_support_dir).expanduser()
    launchd_log_dir = Path(args.launchd_log_dir).expanduser()
    wrapper_path = launchd_support_dir / DEFAULT_WRAPPER_NAME
    enable_online_candidate = not args.disable_online_candidate
    enable_historical_candidate = not args.disable_historical_candidate
    wrapper_content = build_launch_agent_wrapper_script(
        project_dir=PROJECT_DIR,
        python_executable=args.python_executable,
        conda_executable=args.conda_executable,
        obsidian_dir=args.obsidian_dir,
        enable_online_candidate=enable_online_candidate,
        enable_historical_candidate=enable_historical_candidate,
        historical_candidate_cadence=args.historical_candidate_cadence,
        historical_candidate_day=args.historical_candidate_day,
        historical_candidate_weekday=args.historical_candidate_weekday,
    )
    write_launch_agent_wrapper_script(wrapper_path, wrapper_content)
    payload = build_launch_agent_plist(
        project_dir=PROJECT_DIR,
        launchd_support_dir=launchd_support_dir,
        launchd_log_dir=launchd_log_dir,
        python_executable=args.python_executable,
        conda_executable=args.conda_executable,
        obsidian_dir=args.obsidian_dir,
        hour=args.hour,
        minute=args.minute,
        enable_online_candidate=enable_online_candidate,
        enable_historical_candidate=enable_historical_candidate,
        historical_candidate_cadence=args.historical_candidate_cadence,
        historical_candidate_day=args.historical_candidate_day,
        historical_candidate_weekday=args.historical_candidate_weekday,
    )
    write_plist(plist_path.expanduser(), payload)
    if args.load:
        load_launch_agent(plist_path.expanduser())
    print(
        {
            "plist_path": str(plist_path.expanduser()),
            "installed": bool(args.install),
            "loaded": bool(args.load),
            "label": payload["Label"],
            "daily_time": payload["StartCalendarInterval"],
            "wrapper_path": str(wrapper_path),
            "online_candidate_enabled": enable_online_candidate,
            "historical_candidate_enabled": enable_historical_candidate,
            "historical_candidate_cadence": args.historical_candidate_cadence,
            "historical_candidate_weekday": args.historical_candidate_weekday,
        }
    )


if __name__ == "__main__":
    main()
