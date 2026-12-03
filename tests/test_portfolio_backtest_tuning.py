# -*- coding: utf-8 -*-
"""Backtest tuning: strategy registry, risk exits, and walk-forward guards."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from api.v1.endpoints.backtest import list_portfolio_strategies
from src.core.portfolio_backtest import (
    BacktestConfig,
    PortfolioBacktestEngine,
    PortfolioBar,
    signals_for_ma_trend,
    signals_for_rsi_reversion,
)
from src.core.portfolio_walkforward import (
    DEGENERATE_OBJECTIVES,
    expand_param_grid,
    validate_objective,
)
from src.services.portfolio_backtest_service import (
    COST_PROFILES,
    STRATEGIES,
    PortfolioBacktestService,
)

DAY0 = date(2026, 1, 5)


def _day(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def _bar(offset: int, price: float) -> PortfolioBar:
    return PortfolioBar(
        date=_day(offset),
        open=price,
        high=price,
        low=price,
        close=price,
        prev_close=price,
        price_adjustment="none",
        source_batch_id="tuning",
    )


def _series(prices) -> list[PortfolioBar]:
    return [_bar(i, price) for i, price in enumerate(prices)]


def test_strategy_registry_exposes_four_strategies() -> None:
    assert set(STRATEGIES) == {"buy_and_hold", "ma_cross", "ma_trend", "rsi_reversion"}
    assert COST_PROFILES["cn_2023"]["stamp_duty_rate"] == 0.0005
    assert COST_PROFILES["cn_conservative"]["stamp_duty_rate"] == 0.001
    payload = list_portfolio_strategies()
    assert payload["default_strategy"] == "ma_trend"
    assert {item["id"] for item in payload["strategies"]} == set(STRATEGIES)
    assert payload["walkforward_defaults"]["train_days"] >= 200


def test_ma_trend_and_rsi_signals_are_deterministic() -> None:
    prices = []
    value = 100.0
    for i in range(320):
        value += 0.15 if i < 200 else -0.25
        prices.append(value)
    bars = _series(prices)
    first = signals_for_ma_trend(bars)
    assert first == signals_for_ma_trend(bars)
    assert all(action in ("buy", "sell") for action in first.values())

    rsi_prices = [100.0] * 16 + [100 - i for i in range(1, 15)] + [90 + i for i in range(1, 15)]
    rsi_bars = _series(rsi_prices)
    signals = signals_for_rsi_reversion(rsi_bars)
    assert signals == signals_for_rsi_reversion(rsi_bars)
    assert any(action == "buy" for action in signals.values())


def test_stop_loss_triggers_close_decision_next_open_fill() -> None:
    bars = _series([10.0, 10.0, 9.0, 9.0])
    result = PortfolioBacktestEngine(
        BacktestConfig(initial_cash=100_000, stop_loss_pct=5.0)
    ).run(bars=bars, signals={_day(0): "buy"}, code="000001")
    fills = result["trades"]
    assert [fill["side"] for fill in fills] == ["buy", "sell"]
    assert fills[1]["trade_date"] == _day(3).isoformat()
    assert result["summary"]["risk_exit_counts"]["stop_loss"] == 1


def test_take_profit_is_optional_and_close_based() -> None:
    bars = _series([10.0, 10.0, 11.0, 11.0])
    result = PortfolioBacktestEngine(
        BacktestConfig(initial_cash=100_000, take_profit_pct=8.0)
    ).run(bars=bars, signals={_day(0): "buy"}, code="000001")
    fills = result["trades"]
    assert [fill["side"] for fill in fills] == ["buy", "sell"]
    assert fills[1]["trade_date"] == _day(3).isoformat()
    assert result["summary"]["risk_exit_counts"]["take_profit"] == 1


def test_expand_param_grid_supports_trend_and_rejects_unknown_keys() -> None:
    combos = expand_param_grid("ma_trend")
    assert combos[0] == {"fast": 20, "slow": 120, "trend": 200}
    with pytest.raises(ValueError):
        expand_param_grid("ma_trend", {"bogus": [1]})
    with pytest.raises(ValueError):
        expand_param_grid("unsupported")


def test_degenerate_objectives_are_rejected() -> None:
    for objective in DEGENERATE_OBJECTIVES:
        with pytest.raises(ValueError):
            validate_objective(objective)
    assert validate_objective("calmar_ratio") == "max"
    assert validate_objective("max_drawdown_pct") == "min"


def test_service_applies_cost_profile_and_request_override() -> None:
    settings = PortfolioBacktestService.resolve_settings({"cost_profile": "cn_conservative"})
    assert settings["stamp_duty_rate"] == 0.001
    overridden = PortfolioBacktestService.resolve_settings(
        {"cost_profile": "cn_2023", "stamp_duty_rate": 0.0}
    )
    assert overridden["stamp_duty_rate"] == 0.0
    with pytest.raises(ValueError):
        PortfolioBacktestService.resolve_settings({"cost_profile": "bogus"})
