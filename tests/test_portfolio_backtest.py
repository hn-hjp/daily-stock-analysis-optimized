# -*- coding: utf-8 -*-
"""Batch 4 / B1: executable strategy backtest (rules + metrics + fail-closed)."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from api.v1.endpoints.backtest import (
    PortfolioBacktestFromDbRequest,
    PortfolioBacktestRequest,
    PortfolioBarPayload,
    run_portfolio_backtest,
    run_portfolio_backtest_from_db,
)
from src.core.portfolio_backtest import (
    BacktestConfig,
    PortfolioBacktestEngine,
    PortfolioBar,
    limit_pct_for_code,
    signals_for_buy_and_hold,
    signals_for_ma_cross,
)
from src.services.portfolio_backtest_service import PortfolioBacktestService
from src.storage import DatabaseManager, PortfolioTrade

DAY0 = date(2026, 1, 5)


def _day(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def _bar(offset: int, price: float, *, adjustment: str = "none", batch: str = "b1") -> PortfolioBar:
    return PortfolioBar(
        date=_day(offset),
        open=price,
        high=price,
        low=price,
        close=price,
        prev_close=10.0 if offset else None,
        price_adjustment=adjustment,
        source_batch_id=batch,
    )


def _series(prices, **kwargs) -> list[PortfolioBar]:
    return [_bar(i, price, **kwargs) for i, price in enumerate(prices)]


def _run(bars, signals, **config):
    return PortfolioBacktestEngine(BacktestConfig.from_dict(config)).run(
        bars=bars, signals=signals, code="000001"
    )


# -- rule 1/2: decision-trade separation and T+1 --------------------------

def test_signal_at_day0_fills_at_day1_open() -> None:
    bars = _series([10.0, 10.0, 10.2, 10.3])
    result = _run(bars, {_day(0): "buy"})
    assert result["able"] is True
    fills = result["trades"]
    assert len(fills) == 1
    assert fills[0]["trade_date"] == _day(1).isoformat()
    assert fills[0]["side"] == "buy"
    # open 10.00 + 1 tick adverse slippage
    assert fills[0]["price"] == 10.01


def test_t_plus_1_blocks_same_day_sell() -> None:
    bars = _series([10.0, 10.0, 10.2, 10.3, 10.4])
    result = _run(bars, {_day(0): "buy", _day(1): "sell"})
    dates = [t["trade_date"] for t in result["trades"]]
    assert dates == [_day(1).isoformat(), _day(2).isoformat()]


def test_no_fill_without_second_bar() -> None:
    result = _run(_series([10.0]), {_day(0): "buy"})
    assert result["able"] is False
    assert result["unable_reason"] == "insufficient_bars"


# -- rule 3: limit up/down ----------------------------------------------

def test_limit_up_buy_is_refused() -> None:
    bars = [
        _bar(0, 10.0),
        PortfolioBar(_day(1), 11.0, 11.0, 11.0, 11.0, 10.0, "none", "b1"),
        _bar(2, 11.0),
    ]
    result = _run(bars, {_day(0): "buy"})
    assert result["trades"] == []
    assert any(
        "涨停价不可买入" in item["reason"] for item in result["rejected_orders"]
    )


def test_limit_down_sell_is_refused() -> None:
    bars = [
        _bar(0, 10.0),
        _bar(1, 10.0),
        PortfolioBar(_day(2), 9.0, 9.0, 9.0, 9.0, 10.0, "none", "b1"),
        _bar(3, 9.5),
    ]
    result = _run(bars, {_day(0): "buy", _day(1): "sell"})
    assert len(result["trades"]) == 1  # buy only
    assert any(
        "跌停价不可卖出" in item["reason"] for item in result["rejected_orders"]
    )


def test_limit_pct_by_board() -> None:
    assert limit_pct_for_code("000338") == 0.10
    assert limit_pct_for_code("300750") == 0.20
    assert limit_pct_for_code("688981") == 0.20
    assert limit_pct_for_code("830001") == 0.30


# -- rules 4/5/6: slippage, lots, fees ----------------------------------

def test_whole_lots_and_no_silent_shrinking() -> None:
    bars = _series([10.0, 10.0, 10.2])
    result = _run(bars, {_day(0): "buy"}, initial_cash=100_000)
    quantity = result["trades"][0]["quantity"]
    assert quantity % 100 == 0
    assert quantity > 0

    poor = _run(bars, {_day(0): "buy"}, initial_cash=500)
    assert poor["trades"] == []
    assert any(
        "现金不足 1 手" in item["reason"] for item in poor["rejected_orders"]
    )


def test_fees_and_fifo_realized_pnl() -> None:
    bars = _series([10.0, 10.0, 10.5, 10.5])
    result = _run(
        bars,
        {_day(0): "buy", _day(1): "sell"},
        initial_cash=10_000,
        min_commission=5.0,
    )
    buy, sell = result["trades"][0], result["trades"][1]
    assert buy["fee"] >= 5.0  # includes transfer fee
    assert sell["tax"] > 0 and buy["tax"] == 0
    assert result["summary"]["realized_pnl"] == pytest.approx(
        (sell["price"] - buy["price"]) * buy["quantity"], rel=1e-6
    )
    assert result["summary"]["final_equity"] > 0


def test_trade_dict_matches_portfolio_trade_columns() -> None:
    result = _run(_series([10.0, 10.0, 10.2]), {_day(0): "buy"})
    columns = {column.name for column in PortfolioTrade.__table__.columns}
    payload = set(result["trades"][0])
    assert payload.issubset(columns)
    assert {"symbol", "trade_date", "side", "quantity", "price", "fee", "tax"} <= payload


# -- rule 7: fail-closed on mixed / unknown adjustment -------------------

def test_mixed_adjustment_is_fail_closed() -> None:
    bars = [_bar(0, 10.0, adjustment="forward"), _bar(1, 10.0, adjustment="none"), _bar(2, 10.2)]
    result = _run(bars, {_day(0): "buy"})
    assert result["able"] is False
    assert result["unable_reason"] == "mixed_price_adjustment"
    assert result["trades"] == [] and result["summary"] is None


def test_unknown_adjustment_is_fail_closed() -> None:
    bars = [
        PortfolioBar(_day(i), 10.0, 10.0, 10.0, 10.0, 10.0, None, "b1")
        for i in range(3)
    ]
    result = _run(bars, {_day(0): "buy"})
    assert result["able"] is False
    assert result["unable_reason"] == "unknown_price_adjustment"


def test_cross_batch_is_only_a_warning() -> None:
    bars = [_bar(0, 10.0, batch="b1"), _bar(1, 10.0, batch="b2"), _bar(2, 10.2, batch="b2")]
    result = _run(bars, {_day(0): "buy"})
    assert result["able"] is True
    assert result["data_quality"]["batches"]["mixed"] is True


# -- metrics / reproducibility / limitations ----------------------------

def test_summary_contains_required_metrics() -> None:
    prices = [10.0 + 0.1 * i if i < 20 else 12.0 - 0.05 * (i - 20) for i in range(40)]
    result = _run(_series(prices), {_day(0): "buy", _day(25): "sell"})
    summary = result["summary"]
    for key in (
        "total_return_pct",
        "cagr_pct",
        "sharpe_ratio",
        "max_drawdown_pct",
        "trade_count",
        "closed_trade_win_rate_pct",
        "final_equity",
    ):
        assert key in summary
    assert summary["max_drawdown_pct"] >= 0
    assert len(result["equity_curve"]) == len(prices)
    assert len(result["limitations"]) == 3


def test_fixed_snapshot_is_reproducible() -> None:
    bars = _series([10.0, 10.1, 10.2, 9.9, 10.3, 10.4])
    first = _run(bars, {_day(0): "buy", _day(3): "sell"})
    second = _run(bars, {_day(0): "buy", _day(3): "sell"})
    assert first == second


def test_config_from_dict_ignores_unknown_keys() -> None:
    config = BacktestConfig.from_dict({"initial_cash": 5000, "bogus": 1})
    assert config.initial_cash == 5000
    assert config.lot_size == 100


def test_builtin_signals_are_deterministic() -> None:
    bars = _series([10.0 + (i % 7) * 0.2 for i in range(40)])
    assert signals_for_buy_and_hold(bars) == {_day(0): "buy"}
    assert signals_for_ma_cross(bars) == signals_for_ma_cross(bars)
    assert all(action in ("buy", "sell") for action in signals_for_ma_cross(bars).values())


# -- service / API adapters ---------------------------------------------

@pytest.fixture()
def db(tmp_path):
    DatabaseManager.reset_instance()
    path = tmp_path / "portfolio.db"
    manager = DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")
    yield manager
    DatabaseManager.reset_instance()


def _seed(db, code: str = "000001") -> None:
    for i, price in enumerate([10.0, 10.1, 10.2, 10.3, 10.4, 10.5]):
        df = pd.DataFrame(
            {
                "date": [pd.Timestamp(_day(i))],
                "open": [price],
                "high": [price],
                "low": [price],
                "close": [price],
                "volume": [1000.0],
                "amount": [price * 1000],
                "pct_chg": [1.0],
            }
        )
        db.save_daily_data(df, code, data_source="TushareFetcher", price_adjustment="none")


def test_service_from_db_returns_an_executable_result(db) -> None:
    _seed(db)
    result = PortfolioBacktestService(db).run_from_db(
        code="000001",
        start_date=_day(0),
        end_date=_day(5),
        strategy="buy_and_hold",
        config={"initial_cash": 100_000},
    )
    assert result["strategy"] == "buy_and_hold"
    assert result["able"] is True
    assert result["trades"] and result["summary"]["final_equity"] > 0
    assert result["config"]["limit_pct"] == 0.10


def test_service_rejects_unknown_strategy(db) -> None:
    _seed(db)
    with pytest.raises(ValueError):
        PortfolioBacktestService(db).run_from_db(
            code="000001", start_date=_day(0), end_date=_day(5), strategy="bogus"
        )


def test_direct_api_endpoint_works_with_supplied_bars() -> None:
    payload = PortfolioBacktestRequest(
        code="000001",
        bars=[
            PortfolioBarPayload(
                date=_day(i), open=price, high=price, low=price, close=price,
                price_adjustment="none",
            )
            for i, price in enumerate([10.0, 10.0, 10.2])
        ],
        signals={_day(0).isoformat(): "buy"},
    )
    result = run_portfolio_backtest(payload)
    assert result["able"] is True
    assert result["trades"][0]["trade_date"] == _day(1).isoformat()


def test_from_db_endpoint_returns_readonly_result(db) -> None:
    _seed(db)
    payload = PortfolioBacktestFromDbRequest(
        code="000001", start_date=_day(0), end_date=_day(5), strategy="buy_and_hold"
    )
    result = run_portfolio_backtest_from_db(payload, db_manager=db)
    assert result["able"] is True
    assert result["requested_range"] == [_day(0).isoformat(), _day(5).isoformat()]
