# -*- coding: utf-8 -*-
"""Batch 1 / A1: additive sample-size reliability verdict.

Borrowed design from tick-stock-panel ``backtest/guards.py`` (degenerate
objectives + fail-closed ``n_trades``). The contract under test: **no
existing numeric metric is changed or suppressed**.
"""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import dataclass
from datetime import date, timedelta
from unittest.mock import patch

from src.core.backtest_engine import BacktestEngine
from src.services.backtest_service import BacktestService
from src.storage import BacktestSummary


@dataclass
class FakeResult:
    eval_status: str = "completed"
    position_recommendation: str = "long"
    outcome: str = "win"
    direction_correct: bool | None = True
    stock_return_pct: float | None = 1.0
    simulated_return_pct: float | None = 1.0
    hit_stop_loss: bool | None = False
    hit_take_profit: bool | None = False
    first_hit: str | None = "neither"
    first_hit_trading_days: int | None = None
    operation_advice: str | None = "买入"
    analysis_date: date | None = None


def _summary(rows, **kwargs):
    params = dict(
        results=rows,
        scope="overall",
        code="__overall__",
        eval_window_days=1,
        engine_version="v1.1",
    )
    params.update(kwargs)
    return BacktestEngine.compute_summary(**params)


class ReliabilityVerdictTestCase(unittest.TestCase):
    def test_existing_metrics_are_byte_for_byte_unchanged(self) -> None:
        rows = [FakeResult(), FakeResult(outcome="loss", direction_correct=False)]
        s = _summary(rows)
        self.assertEqual(s["total_evaluations"], 2)
        self.assertEqual(s["completed_count"], 2)
        self.assertEqual(s["direction_accuracy_pct"], 50.0)
        self.assertEqual(s["win_rate_pct"], 50.0)
        self.assertEqual(s["avg_stock_return_pct"], 1.0)
        self.assertIsInstance(s["advice_breakdown"], dict)
        # Only additive keys are new.
        for key in ("sample_size_sufficient", "metrics_reliable", "reliability_notes"):
            self.assertIn(key, s)

    def test_small_sample_is_flagged_with_reasons(self) -> None:
        rows = [
            FakeResult(analysis_date=date(2026, 11, d))
            for d in (26, 27)
            for _ in range(10)
        ]
        s = _summary(rows)
        self.assertFalse(s["sample_size_sufficient"])
        self.assertFalse(s["metrics_reliable"])
        notes = " / ".join(s["reliability_notes"])
        self.assertIn("20 条", notes)
        self.assertIn("独立分析日仅 2 个", notes)
        detail = s["diagnostics"]["reliability"]
        self.assertEqual(detail["distinct_analysis_dates"], 2)
        self.assertEqual(detail["completed_samples"], 20)
        self.assertEqual(detail["min_completed_samples"], 30)
        self.assertEqual(detail["min_distinct_trade_dates"], 5)
        self.assertIn("win_rate_pct", detail["degenerate_metrics"])

    def test_large_sample_over_many_dates_is_reliable(self) -> None:
        rows = [
            FakeResult(analysis_date=date(2026, 11, 1) + timedelta(days=i % 12))
            for i in range(40)
        ]
        s = _summary(rows)
        self.assertTrue(s["sample_size_sufficient"])
        self.assertTrue(s["metrics_reliable"])
        self.assertEqual(s["reliability_notes"], [])

    def test_missing_date_field_is_fail_closed(self) -> None:
        rows = [FakeResult() for _ in range(40)]
        s = _summary(rows)
        self.assertFalse(s["sample_size_sufficient"])
        self.assertFalse(s["metrics_reliable"])
        self.assertTrue(any("缺少分析日期" in n for n in s["reliability_notes"]))

    def test_insufficient_rows_are_not_counted_as_samples(self) -> None:
        rows = [FakeResult(eval_status="insufficient_data") for _ in range(100)]
        s = _summary(rows)
        self.assertEqual(s["completed_count"], 0)
        self.assertFalse(s["sample_size_sufficient"])
        self.assertIsNone(s["direction_accuracy_pct"])

    def test_thresholds_are_configurable_by_env(self) -> None:
        rows = [FakeResult(analysis_date=date(2026, 11, 26)) for _ in range(3)]
        with patch.dict(
            os.environ,
            {
                "BACKTEST_MIN_COMPLETED_SAMPLES": "2",
                "BACKTEST_MIN_DISTINCT_TRADE_DATES": "1",
            },
        ):
            s = _summary(rows)
        self.assertTrue(s["sample_size_sufficient"])
        self.assertTrue(s["metrics_reliable"])

    def test_invalid_env_threshold_falls_back_to_default(self) -> None:
        with patch.dict(os.environ, {"BACKTEST_MIN_COMPLETED_SAMPLES": "not-a-number"}):
            verdict = BacktestEngine.assess_reliability([], 0)
        self.assertEqual(verdict["reliability"]["min_completed_samples"], 30)

    def test_persisted_summary_readback_exposes_same_fields(self) -> None:
        detail = {
            "sample_size_sufficient": False,
            "metrics_reliable": False,
            "reliability_notes": ["样本不足"],
            "completed_samples": 1,
        }
        row = BacktestSummary(
            scope="overall",
            code="__overall__",
            eval_window_days=1,
            engine_version="v1.1",
            completed_count=1,
            diagnostics_json=json.dumps({"reliability": detail}),
        )
        out = BacktestService._summary_to_dict(row)
        self.assertFalse(out["sample_size_sufficient"])
        self.assertFalse(out["metrics_reliable"])
        self.assertEqual(out["reliability_notes"], ["样本不足"])
        self.assertEqual(out["direction_accuracy_pct"], None)

    def test_legacy_summary_without_reliability_is_fail_closed(self) -> None:
        row = BacktestSummary(
            scope="overall",
            code="__overall__",
            eval_window_days=1,
            engine_version="v1.1",
            completed_count=100,
            diagnostics_json="{}",
        )
        out = BacktestService._summary_to_dict(row)
        self.assertFalse(out["sample_size_sufficient"])
        self.assertEqual(out["reliability_notes"], [])


if __name__ == "__main__":
    unittest.main()
