from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any


LABEL = "com.hotel-icon.daily-savings-email"
WRAPPER_NAME = "run_daily_savings_email.sh"


def build_wrapper_script(project_dir: Path, python_executable: str) -> str:
    project = Path(project_dir).expanduser().resolve()
    entrypoint = project / "control_online_recommend_email" / "run_daily_savings_report.py"
    env_file = Path.home() / "Library" / "Application Support" / "HotelIconDailySavings" / "daily_savings.env"
    return "\n".join(
        [
            "#!/bin/zsh",
            "set -u",
            f"export PYTHONPATH={shlex.quote(str(project))}",
            "export PYTHONUNBUFFERED=1",
            f"if [[ -f {shlex.quote(str(env_file))} ]]; then source {shlex.quote(str(env_file))}; fi",
            "args=()",
            '[[ -n "${HOTELICON_DAILY_SAVINGS_CALCULATION_COMMAND:-}" ]] && args+=(--calculate)',
            '[[ "${HOTELICON_SAVINGS_SEND:-0}" == 1 ]] && args+=(--send --use-existing-smtp-defaults)',
            f'exec {shlex.quote(python_executable)} {shlex.quote(str(entrypoint))} "${{args[@]}}"',
            "",
        ]
    )


def build_launch_agent_plist(
    project_dir: Path,
    support_dir: Path,
    log_dir: Path,
    *,
    hour: int = 8,
    minute: int = 0,
) -> dict[str, Any]:
    del project_dir
    support = Path(support_dir).expanduser().resolve()
    logs = Path(log_dir).expanduser().resolve()
    return {
        "Label": LABEL,
        "ProgramArguments": ["/bin/zsh", str(support / WRAPPER_NAME)],
        "WorkingDirectory": "/",
        "StartCalendarInterval": {
            "Hour": min(max(int(hour), 0), 23),
            "Minute": min(max(int(minute), 0), 59),
        },
        "RunAtLoad": False,
        "StandardOutPath": str(logs / "daily_savings.stdout.log"),
        "StandardErrorPath": str(logs / "daily_savings.stderr.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }
