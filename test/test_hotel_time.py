"""Field timestamps must stay consistent across pandas datetime resolutions."""
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/hotel_icon/control_online_recommend_email"))
from run_online import normalize_history
from load_forecast_accuracy import _match_forecast_actual


class HotelTimeTest(unittest.TestCase):
    def test_mixed_forecast_resolution(self):
        time = pd.DatetimeIndex(["2026-12-02T06:00:00Z"])
        forecast = pd.DataFrame({"target_time_utc": time.as_unit("us"), "forecast_kw": [2201]})
        actual = pd.DataFrame({"datetime_utc": time.as_unit("ns"), "load_kw": [2200]})
        self.assertEqual(_match_forecast_actual(forecast, actual)["actual_kw"].tolist(), [2200])

    def test_utc_seconds(self):
        sample = pd.Timestamp("2026-12-02T04:15:00Z")
        for unit in ("s", "ms", "us", "ns"):
            with self.subTest(unit=unit):
                frame = pd.DataFrame({"_time": pd.DatetimeIndex([sample]).as_unit(unit), "load_kw": [1234.0]})
                self.assertEqual(normalize_history(frame)["ts"].iloc[0], int(sample.timestamp()))


if __name__ == "__main__":
    unittest.main()
