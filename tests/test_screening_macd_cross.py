# -*- coding: utf-8 -*-
# Derived from AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf.
# Licensed under Apache-2.0 and modified for daily_stock_analysis.
"""Tests for the TDX-style MACD cross / zero-axis / histogram-strength filters."""

from __future__ import annotations

import unittest

import pandas as pd

from src.services.screening.daily import _compute_macd_cross_features
from src.services.screening.filter import (
    SnapshotFieldMissingError,
    apply_hard_filters,
    requires_daily_features,
)
from src.services.screening.models import HardFilterConfig


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"code": "full", "name": "Full", "macd_golden_cross": True, "dif_above_zero": True, "macd_hist_above_ma5": True},
            {"code": "no_cross", "name": "NoCross", "macd_golden_cross": False, "dif_above_zero": True, "macd_hist_above_ma5": True},
            {"code": "below_zero", "name": "BelowZero", "macd_golden_cross": True, "dif_above_zero": False, "macd_hist_above_ma5": True},
            {"code": "weak_hist", "name": "WeakHist", "macd_golden_cross": True, "dif_above_zero": True, "macd_hist_above_ma5": False},
        ]
    )


class MacdCrossFilterTestCase(unittest.TestCase):
    def test_all_three_conditions_keep_only_full_match(self) -> None:
        filters = HardFilterConfig(
            exclude_st=False,
            require_macd_golden_cross=True,
            require_dif_above_zero=True,
            require_macd_hist_above_ma5=True,
        )
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["full"])

    def test_golden_cross_alone_keeps_crossing_rows(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_macd_golden_cross=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["full", "below_zero", "weak_hist"])

    def test_dif_above_zero_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_dif_above_zero=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["full", "no_cross", "weak_hist"])

    def test_hist_above_ma5_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_macd_hist_above_ma5=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["full", "no_cross", "below_zero"])

    def test_missing_column_raises(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_dif_above_zero=True)
        with self.assertRaises(SnapshotFieldMissingError):
            apply_hard_filters(pd.DataFrame([{"code": "x"}]), filters)

    def test_requires_daily_features(self) -> None:
        self.assertTrue(requires_daily_features(HardFilterConfig(require_macd_golden_cross=True)))
        self.assertTrue(requires_daily_features(HardFilterConfig(require_dif_above_zero=True)))
        self.assertTrue(requires_daily_features(HardFilterConfig(require_macd_hist_above_ma5=True)))
        self.assertFalse(requires_daily_features(HardFilterConfig(exclude_st=False)))


class MacdCrossFeatureTestCase(unittest.TestCase):
    def test_short_history_returns_all_false(self) -> None:
        close = pd.Series([10.0] * 20)
        self.assertEqual(
            _compute_macd_cross_features(close),
            {
                "macd_golden_cross": False,
                "dif_above_zero": False,
                "macd_hist_above_ma5": False,
            },
        )

    def test_uptrend_flags_are_booleans(self) -> None:
        close = pd.Series([10.0 + i * 0.2 for i in range(60)])
        feat = _compute_macd_cross_features(close)
        for key in ("macd_golden_cross", "dif_above_zero", "macd_hist_above_ma5"):
            self.assertIn(key, feat)
            self.assertIsInstance(feat[key], bool)
        # A steady 60-day uptrend should leave DIF above the zero axis.
        self.assertTrue(feat["dif_above_zero"])


if __name__ == "__main__":
    unittest.main()
