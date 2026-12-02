#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


SITE_DIR = Path(__file__).resolve().parent
SITE_WARNING_ENGINE_DIR = SITE_DIR

if str(SITE_WARNING_ENGINE_DIR) not in sys.path:
    # 这个文件夹要能单独运行，所以只引用 hotel_icon_warning/ 里的 warning_engine。
    sys.path.insert(0, str(SITE_WARNING_ENGINE_DIR))

from warning_engine.periodic_runner import main  # noqa: E402


def _add_default_arg(flag: str, value: Path | str) -> None:
    if flag not in sys.argv:
        sys.argv.extend([flag, str(value)])


if __name__ == "__main__":
    # Hotel ICON 项目的默认 config、state、log 都放在 hotel_icon_warning/ 下面。
    _add_default_arg("--config-json", SITE_DIR / "warning_config.json")
    _add_default_arg("--state-json", SITE_DIR / "runtime" / "hotel_icon_warning_state.json")
    _add_default_arg("--log-path", SITE_DIR / "runtime" / "hotel_icon_warning_runner.log")
    main()
