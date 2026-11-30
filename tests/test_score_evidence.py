import pathlib
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from score_evidence import band_statistics, score_history


class ScoreEvidenceTests(unittest.TestCase):
    def test_band_endpoints_and_open_timing(self):
        prices = pd.Series(np.arange(100., 130.))
        score = pd.DataFrame({"example": [0, 19, 20, 80, 100] + [np.nan] * 25})
        stats = band_statistics(score, prices)["example"]
        self.assertEqual(stats["0"]["5"]["n"], 2)
        self.assertEqual(stats["80"]["5"]["n"], 2)
        self.assertEqual(stats["20"]["5"]["median"], round(500 / 103, 3))
        self.assertEqual(stats["0"]["5"]["baseline_n"], 5)
        self.assertIsNone(stats["40"]["5"]["median"])

    def test_missing_vvix_excludes_only_dependent_scores(self):
        cols = "SPY QQQ RSP SOXX HYG LQD IWM XLY XLP XLK XLU ^VIX ^VIX3M ^VVIX".split()
        close = pd.DataFrame({s: np.arange(100., 200.) for s in cols})
        core = pd.DataFrame(dict(fragility=35, recovery=65, fragility_coverage=100,
                                 recovery_coverage=100), index=close.index)
        volume = close.copy()
        close.loc[99, "^VVIX"] = np.nan
        scores = score_history(close, volume, "SPY", core)
        self.assertTrue(scores.loc[98].notna().all())
        self.assertEqual(set(scores.loc[99].dropna().index), {"fragility", "recovery", "confirmation"})
