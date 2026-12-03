# -*- coding: utf-8 -*-
"""B1: read-only adapter that assembles DB bars for the executable backtest.

Keeps ``PortfolioBacktestEngine`` pure: this module is the only place that
touches the database, and it never writes. The bar rows are read from the
already single-adjustment ``stock_daily`` table (batch 2 rebuild).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from src.core.portfolio_backtest import (
    BacktestConfig,
    PortfolioBacktestEngine,
    PortfolioBar,
    limit_pct_for_code,
    signals_for_buy_and_hold,
    signals_for_ma_cross,
    signals_for_ma_trend,
    signals_for_rsi_reversion,
    strategy_warmup_bars,
)
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

# Strategy registry exposed to the API/WebUI. Defaults are selected from the
# local 5.5-year panel sweep (see docs/backtest-tuning.md).
STRATEGY_SPECS: Dict[str, Dict[str, Any]] = {
    "buy_and_hold": {
        "label_zh": "买入持有",
        "label_en": "Buy & hold",
        "description_zh": "首个交易日收盘决策，次日开盘买入并持有到区间末。作为基准。",
        "description_en": "Buy at the first next open and hold to the end; baseline.",
        "params": [],
        "defaults": {},
    },
    "ma_cross": {
        "label_zh": "MA20/MA120 金叉死叉",
        "label_en": "MA20/MA120 cross",
        "description_zh": "快慢均线金叉买入、死叉卖出；短周期在 A 股噪声与费用下衰减明显。",
        "description_en": "Fast/slow MA cross. Short windows decay under A-share noise and fees.",
        "params": [
            {"name": "fast", "label_zh": "快线", "label_en": "Fast MA", "default": 20, "min": 2, "max": 250},
            {"name": "slow", "label_zh": "慢线", "label_en": "Slow MA", "default": 120, "min": 3, "max": 500},
        ],
        "defaults": {"fast": 20, "slow": 120},
    },
    "ma_trend": {
        "label_zh": "MA20/MA120 + 200 日趋势过滤",
        "label_en": "MA20/MA120 + 200-day trend filter",
        "description_zh": "只在长期趋势之上接受金叉；本地面板中回撤最低、风险调整后最稳。",
        "description_en": "Accept crosses only above the long-term trend; lowest drawdown in the local panel.",
        "params": [
            {"name": "fast", "label_zh": "快线", "label_en": "Fast MA", "default": 20, "min": 2, "max": 250},
            {"name": "slow", "label_zh": "慢线", "label_en": "Slow MA", "default": 120, "min": 3, "max": 500},
            {"name": "trend", "label_zh": "趋势线", "label_en": "Trend MA", "default": 200, "min": 20, "max": 500},
        ],
        "defaults": {"fast": 20, "slow": 120, "trend": 200},
    },
    "rsi_reversion": {
        "label_zh": "RSI(14) 30/70 均值回归",
        "label_en": "RSI(14) 30/70 reversion",
        "description_zh": "超卖买入、超买卖出；本地面板中胜率最高，但回撤仍偏大。",
        "description_en": "Buy oversold, sell overbought; highest win rate locally, still high drawdown.",
        "params": [
            {"name": "period", "label_zh": "周期", "label_en": "Period", "default": 14, "min": 2, "max": 100},
            {"name": "oversold", "label_zh": "超卖线", "label_en": "Oversold", "default": 30, "min": 1, "max": 49},
            {"name": "overbought", "label_zh": "超买线", "label_en": "Overbought", "default": 70, "min": 51, "max": 99},
        ],
        "defaults": {"period": 14, "oversold": 30, "overbought": 70},
    },
}

STRATEGIES = tuple(STRATEGY_SPECS)

COST_PROFILES: Dict[str, Dict[str, float]] = {
    # 2023-08-28 之后：佣金万 2.5（最低 5 元）、卖出印花税 0.05%、过户费 0.001%。
    "cn_2023": {
        "commission_rate": 0.00025,
        "min_commission": 5.0,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
    },
    # 更早年份的保守口径：佣金万 3、印花税 0.1%。
    "cn_conservative": {
        "commission_rate": 0.0003,
        "min_commission": 5.0,
        "stamp_duty_rate": 0.001,
        "transfer_fee_rate": 0.00001,
    },
    "zero": {
        "commission_rate": 0.0,
        "min_commission": 0.0,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
    },
}
DEFAULT_STRATEGY = "ma_trend"
DEFAULT_COST_PROFILE = "cn_2023"


def _int_param(settings: Dict[str, Any], name: str, default: int) -> int:
    value = settings.get(name)
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    if number <= 0:
        raise ValueError(f"{name} 必须为正整数")
    return number


def _float_param(settings: Dict[str, Any], name: str, default: float) -> float:
    value = settings.get(name)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc


class PortfolioBacktestService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def load_bars(self, code: str, start: date, end: date) -> List[PortfolioBar]:
        rows = self.db.get_data_range(code, start, end)
        bars: List[PortfolioBar] = []
        previous_close: Optional[float] = None
        for row in rows:
            close = float(row.close) if row.close is not None else 0.0
            bars.append(
                PortfolioBar(
                    date=row.date,
                    open=float(row.open if row.open is not None else close),
                    high=float(row.high if row.high is not None else close),
                    low=float(row.low if row.low is not None else close),
                    close=close,
                    prev_close=previous_close,
                    price_adjustment=row.price_adjustment,
                    source_batch_id=row.source_batch_id,
                )
            )
            previous_close = close
        return bars

    @staticmethod
    def build_signals(
        bars: List[PortfolioBar], strategy: str, config: Optional[Dict[str, Any]] = None
    ) -> Dict[date, str]:
        settings = dict(config or {})
        if strategy == "buy_and_hold":
            return signals_for_buy_and_hold(bars)
        if strategy == "ma_cross":
            defaults = STRATEGY_SPECS["ma_cross"]["defaults"]
            return signals_for_ma_cross(
                bars,
                fast=_int_param(settings, "fast", defaults["fast"]),
                slow=_int_param(settings, "slow", defaults["slow"]),
            )
        if strategy == "ma_trend":
            defaults = STRATEGY_SPECS["ma_trend"]["defaults"]
            return signals_for_ma_trend(
                bars,
                fast=_int_param(settings, "fast", defaults["fast"]),
                slow=_int_param(settings, "slow", defaults["slow"]),
                trend=_int_param(settings, "trend", defaults["trend"]),
            )
        if strategy == "rsi_reversion":
            defaults = STRATEGY_SPECS["rsi_reversion"]["defaults"]
            return signals_for_rsi_reversion(
                bars,
                period=_int_param(settings, "period", defaults["period"]),
                oversold=_float_param(settings, "oversold", defaults["oversold"]),
                overbought=_float_param(settings, "overbought", defaults["overbought"]),
            )
        raise ValueError(
            f"Unknown strategy {strategy!r}. Available: {', '.join(STRATEGIES)}"
        )

    @staticmethod
    def default_settings() -> Dict[str, Any]:
        """Server-side defaults, overridable per request."""
        from src.config import get_config

        cfg = get_config()
        return {
            "strategy": getattr(cfg, "portfolio_backtest_strategy", DEFAULT_STRATEGY),
            "initial_cash": float(getattr(cfg, "portfolio_backtest_initial_cash", 100_000.0)),
            "cost_profile": str(
                getattr(cfg, "portfolio_backtest_cost_profile", DEFAULT_COST_PROFILE)
            ),
            "stop_loss_pct": float(getattr(cfg, "portfolio_backtest_stop_loss_pct", 0.0)),
            "take_profit_pct": float(getattr(cfg, "portfolio_backtest_take_profit_pct", 0.0)),
            "max_holding_days": int(getattr(cfg, "portfolio_backtest_max_holding_days", 0)),
        }

    @staticmethod
    def resolve_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Merge env defaults → cost profile → request overrides."""
        settings = PortfolioBacktestService.default_settings()
        profile_name = str(
            (config or {}).get("cost_profile", settings.get("cost_profile") or DEFAULT_COST_PROFILE)
        ).strip()
        profile = COST_PROFILES.get(profile_name)
        if profile is None:
            raise ValueError(
                f"未知费用档 {profile_name!r}，可选: {', '.join(COST_PROFILES)}"
            )
        settings.update(profile)
        settings["cost_profile"] = profile_name
        settings.update(dict(config or {}))
        return settings


    def run_from_db(
        self,
        *,
        code: str,
        start_date: date,
        end_date: date,
        strategy: str = "buy_and_hold",
        config: Optional[Dict[str, Any]] = None,
        warmup_bars: int = 0,
    ) -> Dict[str, Any]:
        if start_date > end_date:
            raise ValueError("start_date cannot be after end_date")
        # Walk-forward needs indicator warm-up before an OOS window without
        # letting that warm-up generate trades. Signals are filtered below.
        load_start = (
            start_date - timedelta(days=max(0, int(warmup_bars)) * 3)
            if warmup_bars > 0
            else start_date
        )
        bars = self.load_bars(code, load_start, end_date)
        settings = self.resolve_settings(config)
        price_basis = str(settings.pop("price_basis", "raw")).strip().lower()
        # "strategy" is a registry hint, not a BacktestConfig field.
        settings.pop("strategy", None)
        if settings.get("limit_pct") is None:
            settings["limit_pct"] = limit_pct_for_code(code)

        factor_coverage = 0
        if price_basis == "dynamic":
            # A4: continuous decision prices, exchange prices for fills.
            # Missing/invalid factors refuse to produce a conclusion.
            from src.services.adj_factor_service import AdjFactorService

            adjustment = bars[0].price_adjustment if bars else None
            resolved = AdjFactorService(self.db).resolve_for_bars(
                code, bars, source_adjustment=adjustment
            )
            if not resolved.get("ok"):
                return {
                    "engine": "portfolio_backtest",
                    "code": code,
                    "market": "cn",
                    "able": False,
                    "unable_reason": resolved.get("unable_reason"),
                    "price_basis": "dynamic",
                    "summary": None,
                    "trades": [],
                    "equity_curve": [],
                    "rejected_orders": [],
                    "limitations": resolved.get("limitations", []),
                }
            dynamic_bars: List[PortfolioBar] = []
            previous_raw_close: Optional[float] = None
            for original, priced in zip(bars, resolved["bars"]):
                dynamic_bars.append(
                    PortfolioBar(
                        date=original.date,
                        open=priced.raw_open,
                        high=priced.raw_high,
                        low=priced.raw_low,
                        close=priced.raw_close,
                        prev_close=previous_raw_close,
                        price_adjustment=original.price_adjustment,
                        source_batch_id=original.source_batch_id,
                        decision_close=priced.decision_close,
                    )
                )
                previous_raw_close = priced.raw_close
            bars = dynamic_bars
            factor_coverage = len(bars)

        signals = self.build_signals(bars, strategy, settings)
        if warmup_bars > 0:
            signals = {day: side for day, side in signals.items() if day >= start_date}
        result = PortfolioBacktestEngine(BacktestConfig.from_dict(settings)).run(
            bars=bars,
            signals=signals,
            code=code,
            market="cn",
        )
        result["strategy"] = strategy
        result["price_basis"] = price_basis
        result["cost_profile"] = settings.get("cost_profile")
        if price_basis == "dynamic":
            result["factor_coverage"] = factor_coverage
        result["requested_range"] = [start_date.isoformat(), end_date.isoformat()]
        return result
