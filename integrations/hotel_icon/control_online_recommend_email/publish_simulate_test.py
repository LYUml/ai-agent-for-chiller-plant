#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from run_online import (
    DEFAULT_BUCKET,
    DEFAULT_INFLUX_ORG,
    DEFAULT_INFLUX_URL,
    DEFAULT_SEQUENCE_RECOMMENDATION_MEASUREMENT,
    DEFAULT_TOKEN,
    InfluxFetcher,
    _format_line_protocol,
)


CURRENT_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_JSON = CURRENT_DIR / "runtime" / "last_command.json"
DEFAULT_POINT_MAP_CSV = CURRENT_DIR.parent / "influx_point_map.csv"
LOGICAL_TO_REAL_FIELD = {
    "wcc1 no": "B4F-WCC1-SEQUENCING",
    "wcc2 no": "B4F-WCC2-SEQUENCING",
    "wcc3 no": "B4F-WCC3-SEQUENCING",
    "wcc4 no": "B4F-WCC4-SEQUENCING",
    "demand no": "B4F-WCC-DN",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Publish delayed simulate test batches after recommendation emails are sent."
    )
    parser.add_argument("--input-json", default=str(DEFAULT_INPUT_JSON))
    parser.add_argument(
        "--point-map-csv",
        default=os.getenv("HOTELICON_COMMAND_POINT_MAP_CSV", str(DEFAULT_POINT_MAP_CSV)),
    )
    parser.add_argument(
        "--measurement",
        default=os.getenv(
            "HOTELICON_COMMAND_MEASUREMENT",
            DEFAULT_SEQUENCE_RECOMMENDATION_MEASUREMENT,
        ),
    )
    parser.add_argument("--url", default=os.getenv("HOTELICON_INFLUX_URL", DEFAULT_INFLUX_URL))
    parser.add_argument("--org", default=os.getenv("HOTELICON_INFLUX_ORG", DEFAULT_INFLUX_ORG))
    parser.add_argument("--org-id", default=os.getenv("HOTELICON_INFLUX_ORG_ID", os.getenv("INFLUX_ORG_ID")))
    parser.add_argument("--bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET"))
    parser.add_argument("--token", default=os.getenv("HOTELICON_INFLUX_TOKEN", DEFAULT_TOKEN))
    parser.add_argument("--precision", default="s")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def _load_batches(input_json: Path) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    payload = json.loads(input_json.read_text(encoding="utf-8"))
    batches = payload.get("simulate_test_publish_batches") or []
    if not isinstance(batches, list):
        raise ValueError("simulate_test_publish_batches must be a list")
    return payload, batches


def _unescape_lp_key(value: str) -> str:
    return re.sub(r"\\([ ,=\\])", r"\1", value)


def _split_first_unescaped_space(value: str) -> Tuple[str, str]:
    escaped = False
    for idx, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == " ":
            return value[:idx], value[idx + 1 :]
    raise ValueError("Line protocol line is missing field set")


def _parse_int_field_value(value: str) -> int:
    if not value.endswith("i"):
        raise ValueError(f"Expected integer line-protocol field value, got {value!r}")
    return int(value[:-1])


def _parse_command_line(line: str) -> Tuple[Dict[str, str], Dict[str, int], int]:
    head, ts_text = line.rsplit(" ", 1)
    measurement_tags, field_set = _split_first_unescaped_space(head)
    tag_parts = measurement_tags.split(",")
    tags: Dict[str, str] = {}
    for tag_part in tag_parts[1:]:
        if "=" not in tag_part:
            continue
        key, value = tag_part.split("=", 1)
        tags[_unescape_lp_key(key)] = _unescape_lp_key(value)

    fields: Dict[str, int] = {}
    for field_part in field_set.split(","):
        if "=" not in field_part:
            continue
        key, value = field_part.split("=", 1)
        fields[_unescape_lp_key(key)] = _parse_int_field_value(value)
    return tags, fields, int(ts_text)


def _load_enabled_real_fields(point_map_csv: Path) -> set[str]:
    with point_map_csv.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        enabled_fields = {
            str(row.get("influx_field") or row.get("object_name") or "").strip()
            for row in reader
            if str(row.get("enabled") or "").strip() == "1"
        }
    return {field for field in enabled_fields if field}


def _to_real_command_line(
    line: str,
    *,
    measurement: str,
    enabled_real_fields: set[str],
) -> str:
    tags, fields, ts = _parse_command_line(line)
    real_fields: Dict[str, int] = {}
    for logical_field, real_field in LOGICAL_TO_REAL_FIELD.items():
        if logical_field in fields:
            if real_field not in enabled_real_fields:
                raise ValueError(f"Command field {real_field} is not enabled in point map")
            real_fields[real_field] = int(fields[logical_field])
    if not real_fields:
        raise ValueError("No enabled command fields found in line")

    real_tags = {
        "source": tags.get("source", "codex_online_control"),
        "controller": "chiller_real_publish",
    }
    return _format_line_protocol(measurement, real_tags, real_fields, ts)


def _to_real_command_lines(
    lines: List[str],
    *,
    measurement: str,
    enabled_real_fields: set[str],
) -> List[str]:
    return [
        _to_real_command_line(
            line,
            measurement=measurement,
            enabled_real_fields=enabled_real_fields,
        )
        for line in lines
    ]


def publish_batches(args: argparse.Namespace) -> Dict[str, Any]:
    payload, batches = _load_batches(Path(args.input_json))
    bucket = args.bucket or payload.get("bucket") or DEFAULT_BUCKET
    result_batches: List[Dict[str, Any]] = []
    if not args.dry_run:
        raise ValueError("Only read-only preview is supported.")
    point_map = Path(args.point_map_csv)
    enabled_real_fields = _load_enabled_real_fields(point_map) if point_map.is_file() else None

    for idx, batch in enumerate(batches):
        delay_s = int(batch.get("delay_s", 0) or 0)
        raw_lines = list(batch.get("lines", []) or [])
        lines = raw_lines if enabled_real_fields is None else _to_real_command_lines(
            raw_lines, measurement=args.measurement, enabled_real_fields=enabled_real_fields,
        )
        result_batches.append(
            {
                "batch_index": idx,
                "delay_s": delay_s,
                "line_count": len(lines),
                "published": bool(lines) and not args.dry_run,
                "line_previews": lines,
            }
        )

    return {
        "input_json": str(args.input_json),
        "point_map_csv": str(args.point_map_csv),
        "measurement": args.measurement,
        "bucket": bucket,
        "dry_run": True,
        "mapping": "logical preview" if enabled_real_fields is None else "mapped preview",
        "batch_count": len(batches),
        "line_count": sum(batch["line_count"] for batch in result_batches),
        "batches": result_batches,
    }


def main() -> None:
    args = build_parser().parse_args()
    print(json.dumps(publish_batches(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
