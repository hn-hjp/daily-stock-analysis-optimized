# -*- coding: utf-8 -*-
# Derived from AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf.
# Licensed under Apache-2.0 and modified for daily_stock_analysis.
"""Tests for the TDX-style DIF bullish divergence + exhausted-bearish-momentum filters."""

from __future__ import annotations

import unittest

import pandas as pd

from src.services.screening.daily import _compute_bearish_divergence_features
from src.services.screening.filter import (
    SnapshotFieldMissingError,
    apply_hard_filters,
    requires_daily_features,
)
from src.services.screening.models import HardFilterConfig


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "code": "match",
                "name": "Match",
                "price_new_low": True,
                "dif_not_new_low": True,
                "dif_below_zero": True,
                "macd_hist_below_ma5": True,
            },
            {
                "code": "no_new_low",
                "name": "NoNewLow",
                "price_new_low": False,
                "dif_not_new_low": True,
                "dif_below_zero": True,
                "macd_hist_below_ma5": True,
            },
            {
                "code": "dif_new_low",
                "name": "DifNewLow",
                "price_new_low": True,
                "dif_not_new_low": False,
                "dif_below_zero": True,
                "macd_hist_below_ma5": True,
            },
            {
                "code": "above_zero",
                "name": "AboveZero",
                "price_new_low": True,
                "dif_not_new_low": True,
                "dif_below_zero": False,
                "macd_hist_below_ma5": True,
            },
            {
                "code": "hist_expanding",
                "name": "HistExpanding",
                "price_new_low": True,
                "dif_not_new_low": True,
                "dif_below_zero": True,
                "macd_hist_below_ma5": False,
            },
        ]
    )


class BearishDivergenceFilterTestCase(unittest.TestCase):
    def test_all_four_conditions_keep_only_full_match(self) -> None:
        filters = HardFilterConfig(
            exclude_st=False,
            require_price_new_low=True,
            require_dif_not_new_low=True,
            require_dif_below_zero=True,
            require_macd_hist_below_ma5=True,
        )
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["match"])

    def test_price_new_low_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_price_new_low=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["match", "dif_new_low", "above_zero", "hist_expanding"])

    def test_dif_not_new_low_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_dif_not_new_low=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["match", "no_new_low", "above_zero", "hist_expanding"])

    def test_dif_below_zero_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_dif_below_zero=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["match", "no_new_low", "dif_new_low", "hist_expanding"])

    def test_hist_below_ma5_alone(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_macd_hist_below_ma5=True)
        out = apply_hard_filters(_frame(), filters)
        self.assertEqual(out["code"].tolist(), ["match", "no_new_low", "dif_new_low", "above_zero"])

    def test_missing_column_raises(self) -> None:
        filters = HardFilterConfig(exclude_st=False, require_dif_below_zero=True)
        with self.assertRaises(SnapshotFieldMissingError):
            apply_hard_filters(pd.DataFrame([{"code": "x"}]), filters)

    def test_requires_daily_features(self) -> None:
        self.assertTrue(requires_daily_features(HardFilterConfig(require_price_new_low=True)))
        self.assertTrue(requires_daily_features(HardFilterConfig(require_dif_not_new_low=True)))
        self.assertTrue(requires_daily_features(HardFilterConfig(require_dif_below_zero=True)))
        self.assertTrue(requires_daily_features(HardFilterConfig(require_macd_hist_below_ma5=True)))
        self.assertFalse(requires_daily_features(HardFilterConfig(exclude_st=False)))


class BearishDivergenceFeatureTestCase(unittest.TestCase):
    def test_short_history_returns_all_false(self) -> None:
        close = pd.Series([10.0] * 20)
        low = pd.Series([9.0] * 20)
        self.assertEqual(
            _compute_bearish_divergence_features(close, low),
            {
                "price_new_low": False,
                "dif_not_new_low": False,
                "dif_below_zero": False,
                "macd_hist_below_ma5": False,
            },
        )

    def test_downtrend_flags_are_booleans(self) -> None:
        close = pd.Series([10.0 - i * 0.15 for i in range(60)])
        low = pd.Series([9.7 - i * 0.15 for i in range(60)])
        feat = _compute_bearish_divergence_features(close, low)
        for key in ("price_new_low", "dif_not_new_low", "dif_below_zero", "macd_hist_below_ma5"):
            self.assertIn(key, feat)
            self.assertIsInstance(feat[key], bool)
        # A steady 60-day downtrend keeps DIF below the zero axis.
        self.assertTrue(feat["dif_below_zero"])
        # Persistent slide should print a new 20-day low.
        self.assertTrue(feat["price_new_low"])

    def test_uptrend_dif_is_not_below_zero(self) -> None:
        close = pd.Series([10.0 + i * 0.2 for i in range(60)])
        low = pd.Series([9.8 + i * 0.2 for i in range(60)])
        feat = _compute_bearish_divergence_features(close, low)
        self.assertFalse(feat["dif_below_zero"])


if __name__ == "__main__":
    unittest.main()
