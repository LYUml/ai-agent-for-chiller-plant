from __future__ import annotations

import argparse
import os
import json
from typing import Any

import pandas as pd

from calculated_chwr import calculate_independent_chwr
from run_online import (
    DEFAULT_BUCKET,
    DEFAULT_INFLUX_ORG,
    DEFAULT_INFLUX_URL,
    DEFAULT_MEASUREMENT,
    DEFAULT_TOKEN,
    InfluxFetcher,
    ZONE_DELTA_T_POINTS,
    ZONE_FLOW_POINTS,
    ZONE_SUPPLY_TEMP_POINTS,
)


OUTPUT_FIELD = "AI-CALCULATED-CHWR"
SOURCE_POINTS = [
    ZONE_FLOW_POINTS["guest"],
    ZONE_SUPPLY_TEMP_POINTS["guest"],
    ZONE_DELTA_T_POINTS["guest"],
    ZONE_FLOW_POINTS["hotel"],
    ZONE_SUPPLY_TEMP_POINTS["hotel"],
    ZONE_DELTA_T_POINTS["hotel"],
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=os.getenv("HOTELICON_INFLUX_URL",DEFAULT_INFLUX_URL))
    parser.add_argument("--org", default=os.getenv("HOTELICON_INFLUX_ORG",DEFAULT_INFLUX_ORG))
    parser.add_argument("--org-id", default=None)
    parser.add_argument("--bucket", default=os.getenv("HOTELICON_INFLUX_BUCKET",DEFAULT_BUCKET))
    parser.add_argument("--token", default=os.getenv("HOTELICON_INFLUX_TOKEN",DEFAULT_TOKEN))
    parser.add_argument("--measurement", default=os.getenv("HOTELICON_INFLUX_MEASUREMENT",DEFAULT_MEASUREMENT))
    parser.add_argument("--history-hours", type=int, default=4)
    parser.add_argument("--window-minutes", type=int, default=5)
    return parser


def _clean_value(value: Any) -> float:
    return float(value)


def main() -> None:
    args = build_parser().parse_args()
    fetcher = InfluxFetcher(
        base_url=args.url,
        token=args.token,
        bucket=args.bucket,
        org=args.org,
        org_id=args.org_id,
    )
    try:
        source = fetcher.read_bacnet_points(
            history_hours=args.history_hours,
            window_minutes=args.window_minutes,
            measurement=args.measurement,
            object_names=SOURCE_POINTS,
            point_source="field",
        )
        complete = source.dropna(subset=SOURCE_POINTS).sort_values("_time")
        if complete.empty:
            raise RuntimeError(
                "No aligned Guest and Hotel source row is available; point was not written."
            )
        row = complete.iloc[-1]
        result = calculate_independent_chwr(
            guest_flow=row[ZONE_FLOW_POINTS["guest"]],
            guest_supply_c=row[ZONE_SUPPLY_TEMP_POINTS["guest"]],
            guest_delta_t_c=row[ZONE_DELTA_T_POINTS["guest"]],
            hotel_flow=row[ZONE_FLOW_POINTS["hotel"]],
            hotel_supply_c=row[ZONE_SUPPLY_TEMP_POINTS["hotel"]],
            hotel_delta_t_c=row[ZONE_DELTA_T_POINTS["hotel"]],
        )
        if result.quality != "good" or result.value_c is None:
            raise RuntimeError(
                f"Calculated CHWR quality is {result.quality}; point was not written."
            )

        payload = {
            "field": OUTPUT_FIELD,
            "measurement": args.measurement,
            "source_time_utc": pd.to_datetime(row["_time"], utc=True).isoformat(),
            "published": False,
            "value_c": result.value_c,
            "quality": result.quality,
            "guest_flow": _clean_value(row[ZONE_FLOW_POINTS["guest"]]),
            "guest_supply_c": _clean_value(row[ZONE_SUPPLY_TEMP_POINTS["guest"]]),
            "guest_delta_t_c": _clean_value(row[ZONE_DELTA_T_POINTS["guest"]]),
            "guest_return_c": result.guest_return_c,
            "hotel_flow": _clean_value(row[ZONE_FLOW_POINTS["hotel"]]),
            "hotel_supply_c": _clean_value(row[ZONE_SUPPLY_TEMP_POINTS["hotel"]]),
            "hotel_delta_t_c": _clean_value(row[ZONE_DELTA_T_POINTS["hotel"]]),
            "hotel_return_c": result.hotel_return_c,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    finally:
        fetcher.close()


if __name__ == "__main__":
    main()
