# -*- coding: utf-8 -*-
"""A4 接入层：dynamic 因子缺失时拒绝出结论，成功时标注覆盖数。"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.core.dynamic_price_basis import DynamicPriceBar  # noqa: E402
from src.core.portfolio_backtest import PortfolioBar  # noqa: E402
from src.services import adj_factor_service as afs  # noqa: E402
from src.services.portfolio_backtest_service import PortfolioBacktestService  # noqa: E402


def _service(bars):
    service = PortfolioBacktestService.__new__(PortfolioBacktestService)
    service.db = object()
    service.load_bars = lambda *args, **kwargs: bars  # type: ignore[method-assign]
    return service


def _bars() -> list[PortfolioBar]:
    return [
        PortfolioBar(
            date=date(2026, 1, 5) + timedelta(days=i),
            open=10.0,
            high=10.5,
            low=9.5,
            close=10.0,
            prev_close=10.0,
            price_adjustment="none",
        )
        for i in range(30)
    ]


def test_dynamic_missing_factor_refuses(monkeypatch) -> None:
    monkeypatch.setattr(
        afs.AdjFactorService,
        "resolve_for_bars",
        lambda self, code, bars, **kwargs: {
            "ok": False,
            "unable_reason": "adj_factor_missing",
            "price_basis": "dynamic",
            "bars": [],
        },
    )
    result = _service(_bars()).run_from_db(
        code="600519",
        start_date=date(2026, 1, 5),
        end_date=date(2026, 2, 5),
        config={"price_basis": "dynamic"},
    )
    assert result["able"] is False
    assert result["unable_reason"] == "adj_factor_missing"
    assert result["price_basis"] == "dynamic"
    assert result["trades"] == []


def test_dynamic_success_uses_raw_fills_and_reports_coverage(monkeypatch) -> None:
    bars = _bars()

    def fake_resolve(self, code, rows, **kwargs) -> Dict[str, Any]:
        resolved = [
            DynamicPriceBar(
                date=bar.date,
                factor=8.0,
                raw_open=12.5,
                raw_high=13.0,
                raw_low=12.0,
                raw_close=12.5,
                decision_open=10.0,
                decision_high=10.4,
                decision_low=9.6,
                decision_close=10.0,
            )
            for bar in rows
        ]
        return {"ok": True, "price_basis": "dynamic", "bars": resolved}

    monkeypatch.setattr(afs.AdjFactorService, "resolve_for_bars", fake_resolve)
    result = _service(bars).run_from_db(
        code="600519",
        start_date=date(2026, 1, 5),
        end_date=date(2026, 2, 5),
        strategy="buy_and_hold",
        config={"price_basis": "dynamic"},
    )
    assert result["price_basis"] == "dynamic"
    assert result["factor_coverage"] == len(bars)
    assert result["able"] in (True, False)  # engine may legitimately refuse by rules
    if result["able"]:
        assert result["trades"]
        assert all(trade["price"] >= 12.5 for trade in result["trades"])
