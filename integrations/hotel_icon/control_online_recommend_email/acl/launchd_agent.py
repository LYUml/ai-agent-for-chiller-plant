from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any


DEFAULT_LABEL = "com.hotel-icon.acl-shadow"
DEFAULT_WRAPPER_NAME = "run_acl_shadow_scheduler_launchd.sh"


def _scheduler_args(
    *,
    package_dir: Path,
    runtime_dir: Path,
    python_executable: str,
    conda_executable: str,
    obsidian_dir: str,
    enable_online_candidate: bool,
    enable_historical_candidate: bool,
    historical_candidate_cadence: str,
    historical_candidate_day: int,
    historical_candidate_weekday: int,
) -> list[str]:
    scheduler_path = package_dir / "run_acl_shadow_scheduler.py"
    scheduler_log = runtime_dir / "acl_shadow_scheduler.log"

    safe_day = min(max(int(historical_candidate_day), 1), 28)
    safe_weekday = min(max(int(historical_candidate_weekday), 0), 6)
    requested_cadence = str(historical_candidate_cadence).lower()
    safe_cadence = requested_cadence if requested_cadence in {"daily", "weekly", "monthly"} else "weekly"

    args = [
        str(python_executable),
        str(scheduler_path),
        "--once",
        "--obsidian-dir",
        str(obsidian_dir),
        "--log-path",
        str(scheduler_log),
        "--python-executable",
        str(python_executable),
        "--conda-executable",
        str(conda_executable),
        "--historical-candidate-cadence",
        safe_cadence,
        "--historical-candidate-day",
        str(safe_day),
        "--historical-candidate-weekday",
        str(safe_weekday),
    ]
    if enable_historical_candidate:
        args.append("--enable-historical-candidate")
    if enable_online_candidate:
        args.append("--enable-online-candidate")
    return args


def build_launch_agent_wrapper_script(
    *,
    project_dir: Path,
    python_executable: str,
    conda_executable: str,
    obsidian_dir: str,
    enable_online_candidate: bool = True,
    enable_historical_candidate: bool = True,
    historical_candidate_cadence: str = "weekly",
    historical_candidate_day: int = 1,
    historical_candidate_weekday: int = 0,
) -> str:
    """Build a small shell wrapper so launchd starts ACL with a stable environment."""
    project_dir = Path(project_dir).expanduser().resolve()
    package_dir = project_dir / "control_online_recommend_email"
    runtime_dir = package_dir / "runtime"
    args = _scheduler_args(
        package_dir=package_dir,
        runtime_dir=runtime_dir,
        python_executable=python_executable,
        conda_executable=conda_executable,
        obsidian_dir=obsidian_dir,
        enable_online_candidate=enable_online_candidate,
        enable_historical_candidate=enable_historical_candidate,
        historical_candidate_cadence=historical_candidate_cadence,
        historical_candidate_day=historical_candidate_day,
        historical_candidate_weekday=historical_candidate_weekday,
    )
    path_parts = [
        str(Path(conda_executable).expanduser().resolve().parent),
        "/usr/local/bin",
        "/opt/homebrew/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    quoted_command = " ".join(shlex.quote(part) for part in args)
    return "\n".join(
        [
            "#!/bin/zsh",
            "set -u",
            f"export PATH={shlex.quote(':'.join(path_parts))}",
            f"export MPLCONFIGDIR={shlex.quote(str(runtime_dir / '.mplconfig'))}",
            "export PYTHONUNBUFFERED=1",
            f"cd {shlex.quote(str(package_dir))}",
            "printf '[%s] launchd wrapper starting ACL scheduler\\n' \"$(date '+%Y-%m-%d %H:%M:%S %Z')\"",
            f"exec {quoted_command}",
            "",
        ]
    )


def write_launch_agent_wrapper_script(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def build_launch_agent_plist(
    *,
    project_dir: Path,
    launchd_support_dir: Path | None = None,
    launchd_log_dir: Path | None = None,
    python_executable: str,
    conda_executable: str,
    obsidian_dir: str,
    hour: int = 3,
    minute: int = 10,
    enable_online_candidate: bool = True,
    enable_historical_candidate: bool = True,
    historical_candidate_cadence: str = "weekly",
    historical_candidate_day: int = 1,
    historical_candidate_weekday: int = 0,
    label: str = DEFAULT_LABEL,
) -> dict[str, Any]:
    """Build a macOS LaunchAgent plist for ACL shadow automation."""
    project_dir = Path(project_dir).expanduser().resolve()
    package_dir = project_dir / "control_online_recommend_email"
    runtime_dir = package_dir / "runtime"
    support_dir = Path(launchd_support_dir).expanduser().resolve() if launchd_support_dir else (
        Path.home() / "Library" / "Application Support" / "HotelIconACL"
    )
    log_dir = Path(launchd_log_dir).expanduser().resolve() if launchd_log_dir else (
        Path.home() / "Library" / "Logs" / "HotelIconACL"
    )
    stdout_log = log_dir / "acl_launch_agent.stdout.log"
    stderr_log = log_dir / "acl_launch_agent.stderr.log"
    wrapper_path = support_dir / DEFAULT_WRAPPER_NAME

    safe_hour = min(max(int(hour), 0), 23)
    safe_minute = min(max(int(minute), 0), 59)

    return {
        "Label": label,
        "ProgramArguments": ["/bin/zsh", str(wrapper_path)],
        "WorkingDirectory": "/",
        "StartCalendarInterval": {"Hour": safe_hour, "Minute": safe_minute},
        "RunAtLoad": False,
        "StandardOutPath": str(stdout_log),
        "StandardErrorPath": str(stderr_log),
        "EnvironmentVariables": {
            "MPLCONFIGDIR": str(runtime_dir / ".mplconfig"),
            "PYTHONUNBUFFERED": "1",
        },
    }
