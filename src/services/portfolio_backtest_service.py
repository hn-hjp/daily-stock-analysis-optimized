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
)
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

STRATEGIES = ("buy_and_hold", "ma_cross")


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
        if strategy == "buy_and_hold":
            return signals_for_buy_and_hold(bars)
        if strategy == "ma_cross":
            settings = dict(config or {})
            return signals_for_ma_cross(
                bars,
                fast=int(settings.get("fast") or 5),
                slow=int(settings.get("slow") or 20),
            )
        raise ValueError(
            f"Unknown strategy {strategy!r}. Available: {', '.join(STRATEGIES)}"
        )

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
        settings = dict(config or {})
        price_basis = str(settings.pop("price_basis", "raw")).strip().lower()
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
        if price_basis == "dynamic":
            result["factor_coverage"] = factor_coverage
        result["requested_range"] = [start_date.isoformat(), end_date.isoformat()]
        return result
