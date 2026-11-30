# -*- coding: utf-8 -*-
"""Regression tests: one candidate consumes one realtime-quote snapshot per run.

Background
----------
``_build_dsa_candidate_context`` fetches a realtime quote for the candidate
payload, then calls ``DataFetcherManager.get_fundamental_context``. The manager
supports ``realtime_quote=...`` to reuse an already fetched quote, but the
screening service did not pass it, so the valuation block fetched the *same*
quote a second time. Because the two requests are seconds apart, the candidate
payload and its valuation could describe two different prices during trading
hours (and the second fetch consumed most of the 4s fundamental budget).

The fake manager below mirrors that exact behaviour: when ``realtime_quote`` is
absent, it fetches a quote itself. The injected price sequence changes on the
second call so a duplicate fetch is detectable by value, not just by counting.
"""

from __future__ import annotations

import pytest

from src.services import screening_service as svc


class _FakeQuote:
    """Minimal stand-in for UnifiedRealtimeQuote (attribute + to_dict contract)."""

    def __init__(self, code: str, price: float) -> None:
        self.code = code
        self.name = "测试银行"
        self.price = price
        self.change_pct = -1.77
        self.pe_ratio = 5.6
        self.pb_ratio = 0.55
        self.total_mv = 2.3e11
        self.circ_mv = 2.2e11

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "source": "tencent",
            "price": self.price,
            "change_pct": self.change_pct,
            "pe_ratio": self.pe_ratio,
            "pb_ratio": self.pb_ratio,
            "total_mv": self.total_mv,
            "circ_mv": self.circ_mv,
        }


class _FakeFetcherManager:
    """Mirrors DataFetcherManager: valuation fetches its own quote unless reused."""

    def __init__(self, prices: list[float | None]) -> None:
        self.prices = list(prices)
        self.quote_calls = 0
        self.fundamental_calls = 0
        self.reused_quote_prices: list[float | None] = []

    def get_stock_name(self, code: str, allow_realtime: bool = False) -> str:
        return "测试银行"

    def get_realtime_quote(self, code: str, log_final_failure: bool = True, **kwargs):
        self.quote_calls += 1
        index = min(self.quote_calls - 1, len(self.prices) - 1)
        price = self.prices[index]
        if price is None:
            return None
        return _FakeQuote(code, price)

    def get_fundamental_context(self, code: str, budget_seconds=None, **kwargs) -> dict:
        self.fundamental_calls += 1
        if "realtime_quote" in kwargs:
            quote = kwargs["realtime_quote"]
            self.reused_quote_prices.append(getattr(quote, "price", None) if quote else None)
        else:
            # base.py:4509-4513 - standalone callers fetch valuation themselves.
            quote = self.get_realtime_quote(code)
        price = getattr(quote, "price", None) if quote else None
        return {
            "market": "cn",
            "status": "ok" if price else "partial",
            "coverage": {"valuation": "available" if price else "unavailable"},
            "valuation": {
                "status": "ok" if price else "not_supported",
                "data": {
                    "latest_price": price,
                    "pe_ratio": getattr(quote, "pe_ratio", None) if quote else None,
                },
            },
        }


def _build(monkeypatch, prices: list[float | None]):
    manager = _FakeFetcherManager(prices)
    monkeypatch.setattr(svc, "_get_dsa_fetcher_manager", lambda: manager)
    result = svc._build_dsa_candidate_context(
        {"code": "000001", "name": "测试银行"},
        include_news=False,
        include_events=False,
        include_fundamentals=True,
        profile="pre_rank_research",
    )
    return manager, result


def test_candidate_quote_is_fetched_once_and_shared_with_valuation(monkeypatch):
    """The candidate payload and its valuation must use one price snapshot."""
    manager, result = _build(monkeypatch, [12.23, 12.50])

    context = result["dsa_context"]
    # Trustworthiness first: payload and valuation must describe the same price.
    assert context["quote"]["price"] == 12.23
    assert context["fundamentals"]["valuation"]["data"]["latest_price"] == 12.23
    assert manager.quote_calls == 1, "realtime quote was fetched more than once"
    assert manager.fundamental_calls == 1
    assert manager.reused_quote_prices == [12.23]


def test_public_candidate_context_entrypoint_does_not_duplicate_quote(monkeypatch):
    """Apply the same guarantee through the callable exposed to the pipeline."""
    manager = _FakeFetcherManager([12.23, 12.50])
    monkeypatch.setattr(svc, "_get_dsa_fetcher_manager", lambda: manager)
    payload = svc.get_dsa_candidate_context(
        "000001",
        "测试银行",
        include_news=False,
        include_fundamentals=True,
        mode="pre_rank_research",
        candidate_context_cache={},
    )

    assert manager.quote_calls == 1
    assert payload["quote"]["price"] == 12.23
    assert payload["fundamentals"]["valuation"]["data"]["latest_price"] == 12.23


def test_quote_failure_still_allows_valuation_fallback(monkeypatch):
    """A failed first fetch must not suppress the manager's own retry path."""
    manager, result = _build(monkeypatch, [None, 12.50])

    assert manager.quote_calls == 2
    assert manager.fundamental_calls == 1
    assert result["dsa_context"]["quote"] == {}
    assert result["dsa_context"]["fundamentals"]["valuation"]["data"]["latest_price"] == 12.50
    assert "realtime_quote_missing" in result["dsa_context"]["warnings"]


def test_quote_view_preserves_real_manager_valuation_contract():
    """Adapting a real UnifiedRealtimeQuote dict must not lose valuation fields.

    DataFetcherManager reads ``pe_ratio``/``pb_ratio``/``total_mv``/``circ_mv``
    and ``price`` via getattr; SimpleNamespace must expose the same values.
    """
    from data_provider.realtime_types import UnifiedRealtimeQuote

    quote = UnifiedRealtimeQuote(
        code="000001",
        name="测试银行",
        price=12.23,
        change_pct=-1.77,
        pe_ratio=5.6,
        pb_ratio=0.55,
        total_mv=2.3e11,
        circ_mv=2.2e11,
    )
    view = svc._as_realtime_quote_view(svc._remove_non_finite_json_values(quote.to_dict()))

    for field in ("price", "pe_ratio", "pb_ratio", "total_mv", "circ_mv"):
        assert getattr(view, field, None) == getattr(quote, field, None)
    assert svc._as_realtime_quote_view({}) is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
