from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from capacity_shadow.report import (
    IncompleteCapacityShadowReview,
    generate_capacity_shadow_review,
)


DEFAULT_ROOT = Path(__file__).resolve().parent / "runtime" / "capacity_shadow"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate the Hotel ICON seven-day capacity shadow review."
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument(
        "--end-date-hkt",
        help="Review end date in YYYY-MM-DD form; defaults to the latest observed day.",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Write a diagnostic partial review when seven complete days are unavailable.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        review = generate_capacity_shadow_review(
            args.root,
            end_date_hkt=args.end_date_hkt,
            allow_partial=args.allow_partial,
        )
    except (IncompleteCapacityShadowReview, ValueError) as error:
        print(f"capacity shadow review incomplete: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"capacity shadow review write failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(review, ensure_ascii=False, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
