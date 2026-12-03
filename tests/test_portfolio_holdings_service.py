"""Tests for the read-only holdings aggregation used by watchlist separation."""

from __future__ import annotations

import pytest

from src.services import portfolio_holdings_service as service


class _FakePortfolioService:
    def __init__(self, snapshot):
        self._snapshot = snapshot
        self.calls = []

    def get_portfolio_snapshot(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs.get("read_only") is True
        assert kwargs.get("include_realtime") is False
        return self._snapshot


def _snapshot(*accounts):
    return {
        "accounts": list(accounts),
        "as_of": "2026-12-02",
    }


def _account(account_id, name, *positions):
    return {
        "account_id": account_id,
        "account_name": name,
        "positions": list(positions),
    }


def _position(symbol, quantity, *, name=None, market_value_base=0.0, total_cost=0.0, unrealized=0.0):
    return {
        "symbol": symbol,
        "name": name,
        "quantity": quantity,
        "market": "cn",
        "currency": "CNY",
        "total_cost": total_cost,
        "market_value_base": market_value_base,
        "unrealized_pnl_base": unrealized,
        "last_price": 10.0,
        "price_source": "close",
        "price_date": "2026-12-02",
        "price_stale": False,
    }


def test_collect_holdings_aggregates_across_accounts_and_skips_closed(monkeypatch):
    snapshot = _snapshot(
        _account(
            1,
            "主账户",
            _position("600519", 100, name="贵州茅台", market_value_base=180000, total_cost=150000, unrealized=30000),
            _position("000001", 0, name="平安银行"),
        ),
        _account(
            2,
            "备用账户",
            _position("600519", 50, market_value_base=90000, total_cost=80000, unrealized=10000),
            _position("00700", 200, name="腾讯控股", market_value_base=60000, total_cost=50000),
        ),
    )
    fake = _FakePortfolioService(snapshot)
    monkeypatch.setattr(service, "_portfolio_service", lambda: fake)

    payload = service.collect_holdings()

    assert payload["account_count"] == 2
    assert payload["item_count"] == 2
    by_symbol = {item["symbol"]: item for item in payload["items"]}
    assert set(by_symbol) == {"600519", "00700"}
    assert by_symbol["600519"]["quantity"] == pytest.approx(150)
    assert by_symbol["600519"]["account_count"] == 2
    assert by_symbol["600519"]["market_value_base"] == pytest.approx(270000)
    assert by_symbol["600519"]["avg_cost"] == pytest.approx(230000 / 150)
    # Closed position (qty == 0) never appears.
    assert "000001" not in by_symbol


def test_merge_with_holdings_unions_and_dedupes(monkeypatch):
    snapshot = _snapshot(
        _account(1, "主账户", _position("600519", 100), _position("301357", 600)),
    )
    monkeypatch.setattr(service, "_portfolio_service", lambda: _FakePortfolioService(snapshot))

    merged = service.merge_with_holdings(["600519", "000001", "600519"])

    assert merged == ["600519", "000001", "301357"]


def test_merge_with_holdings_fails_open(monkeypatch):
    def boom():
        raise RuntimeError("portfolio db unavailable")

    monkeypatch.setattr(service, "_portfolio_service", boom)

    assert service.merge_with_holdings(["600519"]) == ["600519"]
    assert service.held_watchlist_codes() == []
