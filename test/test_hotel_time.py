"""Field timestamps must stay consistent across pandas datetime resolutions."""
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/hotel_icon/control_online_recommend_email"))
from run_online import normalize_history


class HotelTimeTest(unittest.TestCase):
    def test_utc_seconds(self):
        sample = pd.Timestamp("2026-12-02T04:15:00Z")
        for unit in ("s", "ms", "us", "ns"):
            with self.subTest(unit=unit):
                frame = pd.DataFrame({"_time": pd.DatetimeIndex([sample]).as_unit(unit), "load_kw": [1234.0]})
                self.assertEqual(normalize_history(frame)["ts"].iloc[0], int(sample.timestamp()))


if __name__ == "__main__":
    unittest.main()
