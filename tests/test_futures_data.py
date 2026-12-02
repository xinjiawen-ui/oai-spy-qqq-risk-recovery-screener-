import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from futures_data import NY, daily_frame


class FuturesSessions(unittest.TestCase):
    def test_overnight_quote_excluded_and_futures_prices_unadjusted(self):
        times = [dt.datetime(2026, 12, 1, hour, tzinfo=NY) for hour in (0, 22)]
        response = {"timestamp": [int(t.timestamp()) for t in times],
                    "indicators": {"quote": [{"open": [7300, 7400], "close": [7415, 7393]}],
                                   "adjclose": [{"adjclose": [7200, 7210]}]}}
        with patch("futures_data.chart", return_value=response):
            frame = daily_frame("ES1", "1y", times[1])
            self.assertEqual(frame.close.tolist(), [7415])
            self.assertTrue(daily_frame("ES1", "1y", times[0].replace(hour=16)).empty)
