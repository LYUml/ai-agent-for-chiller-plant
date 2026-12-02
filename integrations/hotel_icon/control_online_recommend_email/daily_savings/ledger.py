from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class DeliveryLedger:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def append(self, record: dict[str, Any]) -> None:
        if not record.get("date_key") or not record.get("event"):
            raise ValueError("ledger record requires date_key and event")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        with self.path.open("ab") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

    def _all_records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        lines = self.path.read_bytes().splitlines()
        for index, raw_line in enumerate(lines):
            if not raw_line.strip():
                continue
            try:
                value = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                if index == len(lines) - 1:
                    break
                raise ValueError(f"invalid ledger record at line {index + 1}")
            if not isinstance(value, dict):
                raise ValueError(f"ledger record at line {index + 1} is not an object")
            rows.append(value)
        return rows

    def records(self, date_key: str, audience: str | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self._all_records() if row.get("date_key") == date_key]
        if audience is not None:
            rows = [row for row in rows if row.get("audience") == audience]
        return rows

    def next_attempt(self, date_key: str, audience: str | None = None) -> int:
        attempts = [int(row.get("attempt", 0)) for row in self.records(date_key, audience)]
        return max(attempts, default=0) + 1

    def was_delivered(self, date_key: str, audience: str | None = None) -> bool:
        return any(
            row.get("event") in {"delivered", "manual_resend"}
            for row in self.records(date_key, audience)
        )
