# -*- coding: utf-8 -*-
"""Regression tests: wire price-adjustment isolation into daily-bar read paths.

背景：``stock_daily`` 已能标注每根 K 线的复权口径，但收益计算（回测 / 决策
信号复盘）与趋势指标仍会读到混合口径窗口，导致 close 序列在口径切换点跳变。

本文件覆盖：
1. 窗口口径评估工具（mixed / 单一 / 旧对象无标记）
2. 锚点口径读取（受 ``STOCK_DAILY_READ_ADJUSTMENT_POLICY`` 控制）
3. ``StockRepository.get_forward_bars`` 按单一口径过滤
4. ``resolve_stock_daily_window`` 用锚点口径读取 forward bars
5. ``BacktestEngine`` 两个入口拒绝 mixed 窗口、接受单一口径窗口
6. 旧 fake bar（无 ``price_adjustment`` 字段）行为不变
7. ``off`` 策略恢复改动前行为
8. 趋势链路 mixed 序列收敛到最新明确口径
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from src.core import price_adjustment as pa
from src.core.backtest_engine import BacktestEngine, EvaluationConfig
from src.repositories.stock_repo import StockRepository
from src.services.stock_daily_window_resolver import resolve_stock_daily_window
from src.storage import DatabaseManager


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

@pytest.fixture()
def db(tmp_path, monkeypatch):
    """Fresh isolated SQLite database per test."""
    DatabaseManager.reset_instance()
    monkeypatch.delenv(pa.READ_POLICY_ENV, raising=False)
    monkeypatch.delenv(pa.POLICY_ENV, raising=False)
    path = tmp_path / "read_adjust.db"
    manager = DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")
    yield manager, path
    DatabaseManager.reset_instance()


def _seed(manager: DatabaseManager, code: str, rows) -> None:
    """rows: iterable of (day, close, adjustment)."""
    for day, close, adjustment in rows:
        df = pd.DataFrame(
            {
                "date": [pd.Timestamp(day)],
                "open": [close - 0.1],
                "high": [close + 0.1],
                "low": [close - 0.2],
                "close": [close],
                "volume": [1000.0],
                "amount": [close * 1000.0],
                "pct_chg": [1.0],
            }
        )
        manager.save_daily_data(
            df, code, "TushareFetcher", price_adjustment=adjustment
        )


def _bar(day: date, close: float = 100.0, adjustment=None, *, with_marker=True):
    if not with_marker:
        return SimpleNamespace(date=day, high=close + 1, low=close - 1, close=close)
    return SimpleNamespace(
        date=day,
        high=close + 1,
        low=close - 1,
        close=close,
        price_adjustment=adjustment,
    )


def _config(days: int = 2) -> EvaluationConfig:
    return EvaluationConfig(eval_window_days=days, neutral_band_pct=2.0)


# --------------------------------------------------------------------------
# 1. window assessment helpers
# --------------------------------------------------------------------------

def test_assess_window_adjustment_detects_mixed_and_legacy_objects():
    mixed = pa.assess_window_adjustment(
        [_bar(date(2026, 1, 5), adjustment="forward"), _bar(date(2026, 1, 6), adjustment="none")]
    )
    assert mixed["applicable"] is True
    assert mixed["mixed"] is True
    assert mixed["adjustments"] == ["forward", "none"]

    single = pa.assess_window_adjustment(
        [_bar(date(2026, 1, 5), adjustment="qfq"), _bar(date(2026, 1, 6), adjustment="前复权")]
    )
    assert single["mixed"] is False
    assert single["adjustment"] == pa.FORWARD

    legacy = pa.assess_window_adjustment(
        [_bar(date(2026, 1, 5), with_marker=False)]
    )
    assert legacy["applicable"] is False
    assert legacy["mixed"] is False


def test_read_adjustment_for_anchor_respects_policy(monkeypatch):
    anchor = SimpleNamespace(close=10.0, price_adjustment="qfq")
    assert pa.read_adjustment_for_anchor(anchor) == pa.FORWARD
    assert pa.read_adjustment_for_anchor(SimpleNamespace(close=10.0)) is None
    assert pa.read_adjustment_for_anchor(
        SimpleNamespace(close=10.0, price_adjustment=None)
    ) is None

    monkeypatch.setenv(pa.READ_POLICY_ENV, pa.READ_POLICY_OFF)
    assert pa.read_adjustment_for_anchor(anchor) is None

    monkeypatch.setenv(pa.READ_POLICY_ENV, "bogus")
    assert pa.read_adjustment_for_anchor(anchor) == pa.FORWARD


def test_select_consistent_bars_keeps_latest_explicit_adjustment():
    bars = [
        _bar(date(2026, 1, 5), adjustment="forward"),
        _bar(date(2026, 1, 6), adjustment="forward"),
        _bar(date(2026, 1, 7), adjustment="none"),
        _bar(date(2026, 1, 8), adjustment="none"),
    ]
    selected, info = pa.select_consistent_bars(bars)
    assert info["mixed"] is True
    assert info["adjustment"] == pa.NONE
    assert info["dropped"] == 2
    assert [b.price_adjustment for b in selected] == ["none", "none"]

    clean = [_bar(date(2026, 1, 5), adjustment="forward")] * 2
    kept, clean_info = pa.select_consistent_bars(clean)
    assert kept == clean
    assert clean_info["dropped"] == 0


# --------------------------------------------------------------------------
# 2. repository read filter
# --------------------------------------------------------------------------

def test_get_forward_bars_filters_to_anchor_adjustment(db):
    manager, _ = db
    _seed(
        manager,
        "000338",
        [
            ("2026-01-05", 10.0, "forward"),  # anchor day (excluded by > analysis_date)
            ("2026-01-06", 10.1, "forward"),
            ("2026-01-07", 11.0, "none"),
            ("2026-01-08", 10.2, "forward"),
        ],
    )
    repo = StockRepository(manager)
    all_bars = repo.get_forward_bars(
        code="000338", analysis_date=date(2026, 1, 5), eval_window_days=10
    )
    assert len(all_bars) == 3

    forward_only = repo.get_forward_bars(
        code="000338",
        analysis_date=date(2026, 1, 5),
        eval_window_days=10,
        price_adjustment="forward",
    )
    assert [b.close for b in forward_only] == [10.1, 10.2]
    assert all(b.price_adjustment == pa.FORWARD for b in forward_only)


# --------------------------------------------------------------------------
# 3. window resolver passes the anchor adjustment
# --------------------------------------------------------------------------

class _RecordingRepo:
    def __init__(self, start_bar, bars):
        self.start_bar = start_bar
        self.bars = bars
        self.forward_kwargs = None

    def get_daily_on_date(self, *, code, target_date):
        return self.start_bar if self.start_bar.date == target_date else None

    def get_forward_bars(self, *, code, analysis_date, eval_window_days, **kwargs):
        self.forward_kwargs = dict(kwargs)
        adjustment = kwargs.get("price_adjustment")
        rows = self.bars
        if adjustment is not None:
            rows = [b for b in rows if getattr(b, "price_adjustment", None) == adjustment]
        return list(rows)[:eval_window_days]


def test_resolver_passes_anchor_adjustment_and_filters_window():
    start = _bar(date(2024, 1, 5), close=100.0, adjustment="forward")
    forwards = [
        _bar(date(2024, 1, 8), close=101.0, adjustment="forward"),
        _bar(date(2024, 1, 9), close=150.0, adjustment="none"),  # adjustment jump
    ]
    repo = _RecordingRepo(start, forwards)
    window = resolve_stock_daily_window(
        stock_repo=repo,
        code_candidates=("000338",),
        expected_start_date=date(2024, 1, 5),
        eval_window_days=2,
    )
    assert repo.forward_kwargs == {"price_adjustment": "forward"}
    assert [b.close for b in window.forward_bars] == [101.0]


class _LegacyRepo(_RecordingRepo):
    def get_forward_bars(self, *, code, analysis_date, eval_window_days):
        # strict legacy signature: extra keyword would be a TypeError
        self.forward_kwargs = {}
        return list(self.bars)[:eval_window_days]


def test_resolver_keeps_legacy_signature_when_anchor_unmarked():
    start = _bar(date(2024, 1, 5), with_marker=False)
    forwards = [_bar(date(2024, 1, 8), with_marker=False)]
    repo = _LegacyRepo(start, forwards)
    window = resolve_stock_daily_window(
        stock_repo=repo,
        code_candidates=("000338",),
        expected_start_date=date(2024, 1, 5),
        eval_window_days=1,
    )
    assert window is not None
    assert len(window.forward_bars) == 1
    assert repo.forward_kwargs == {}


# --------------------------------------------------------------------------
# 4. backtest engine refuses mixed windows
# --------------------------------------------------------------------------

def test_engine_decision_signal_refuses_mixed_window():
    bars = [
        _bar(date(2026, 1, 6), close=101.0, adjustment="forward"),
        _bar(date(2026, 1, 7), close=150.0, adjustment="none"),
    ]
    result = BacktestEngine.evaluate_decision_signal(
        direction_expected="bullish",
        anchor_date=date(2026, 1, 5),
        start_price=100.0,
        forward_bars=bars,
        config=_config(2),
    )
    assert result["eval_status"] == "unable"
    assert result["unable_reason"] == "mixed_price_adjustment"
    assert "stock_return_pct" not in result


def test_engine_evaluate_single_refuses_mixed_window():
    bars = [
        _bar(date(2026, 1, 6), close=101.0, adjustment="forward"),
        _bar(date(2026, 1, 7), close=150.0, adjustment="none"),
    ]
    result = BacktestEngine.evaluate_single(
        operation_advice="买入",
        analysis_date=date(2026, 1, 5),
        start_price=100.0,
        forward_bars=bars,
        stop_loss=None,
        take_profit=None,
        config=_config(2),
    )
    assert result["eval_status"] == "insufficient_data"
    assert result["unable_reason"] == "mixed_price_adjustment"


def test_engine_accepts_single_adjustment_window():
    bars = [
        _bar(date(2026, 1, 6), close=101.0, adjustment="forward"),
        _bar(date(2026, 1, 7), close=102.0, adjustment="forward"),
    ]
    result = BacktestEngine.evaluate_decision_signal(
        direction_expected="bullish",
        anchor_date=date(2026, 1, 5),
        start_price=100.0,
        forward_bars=bars,
        config=_config(2),
    )
    assert result["eval_status"] == "completed"
    assert round(result["stock_return_pct"], 2) == 2.0


def test_engine_keeps_legacy_bars_without_marker():
    bars = [
        _bar(date(2026, 1, 6), close=101.0, with_marker=False),
        _bar(date(2026, 1, 7), close=102.0, with_marker=False),
    ]
    result = BacktestEngine.evaluate_decision_signal(
        direction_expected="bullish",
        anchor_date=date(2026, 1, 5),
        start_price=100.0,
        forward_bars=bars,
        config=_config(2),
    )
    assert result["eval_status"] == "completed"
    assert round(result["stock_return_pct"], 2) == 2.0


def test_off_policy_restores_legacy_engine_behaviour(monkeypatch):
    monkeypatch.setenv(pa.READ_POLICY_ENV, pa.READ_POLICY_OFF)
    bars = [
        _bar(date(2026, 1, 6), close=101.0, adjustment="forward"),
        _bar(date(2026, 1, 7), close=150.0, adjustment="none"),
    ]
    result = BacktestEngine.evaluate_decision_signal(
        direction_expected="bullish",
        anchor_date=date(2026, 1, 5),
        start_price=100.0,
        forward_bars=bars,
        config=_config(2),
    )
    assert result["eval_status"] == "completed"
