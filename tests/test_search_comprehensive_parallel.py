# -*- coding: utf-8 -*-
"""Regression tests for bounded parallel multi-dimension intelligence search."""

import threading
import time
from datetime import datetime

from src.search_service import BaseSearchProvider, SearchResponse, SearchResult, SearchService


class _SlowProvider(BaseSearchProvider):
    def __init__(self, api_keys, name: str, calls: list):
        super().__init__(api_keys, name)
        self._calls = calls
        self._calls_lock = threading.Lock()

    def _do_search(self, query: str, api_key: str, max_results: int, days: int = 7) -> SearchResponse:
        with self._calls_lock:
            self._calls.append((self.name, query))
        time.sleep(0.12)
        return SearchResponse(
            query=query,
            results=[
                SearchResult(
                    title=f"{self.name}:{query}",
                    snippet="snippet",
                    url=f"https://example.com/{self.name}",
                    source="example.com",
                    published_date=datetime.now().date().isoformat(),
                )
            ],
            provider=self.name,
            success=True,
        )


def test_comprehensive_intel_runs_dimensions_in_bounded_parallel():
    calls = []
    service = SearchService(
        searxng_public_instances_enabled=False,
        news_max_age_days=3,
        news_strategy_profile="short",
    )
    service._providers = [
        _SlowProvider(["key-a"], "ProviderA", calls),
        _SlowProvider(["key-b"], "ProviderB", calls),
        _SlowProvider(["key-c"], "ProviderC", calls),
    ]

    started = time.monotonic()
    results = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=5)
    elapsed = time.monotonic() - started

    assert set(results) == {
        "latest_news",
        "market_analysis",
        "risk_check",
        "announcements",
        "earnings",
    }
    assert len(calls) == 5
    assert {name for name, _ in calls} == {"ProviderA", "ProviderB", "ProviderC"}
    # Serial execution would take >= 0.6s plus 2.5s pacing; bounded parallel
    # should finish well under 1.5s while still keeping the 0.5s per-request pacing.
    assert elapsed < 1.5


def test_comprehensive_intel_keeps_provider_rotation_order():
    calls = []
    service = SearchService(
        searxng_public_instances_enabled=False,
        news_max_age_days=3,
        news_strategy_profile="short",
    )
    service._providers = [
        _SlowProvider(["key-a"], "ProviderA", calls),
        _SlowProvider(["key-b"], "ProviderB", calls),
    ]

    service.search_comprehensive_intel("600519", "贵州茅台", max_searches=4)

    # Provider assignment is decided before submission in the original
    # dimension order; concurrent start order does not change which provider
    # serves which dimension.
    assert len(calls) == 4
    by_marker = {
        "latest": next(name for name, query in calls if "最新" in query),
        "market": next(name for name, query in calls if "研报" in query),
        "risk": next(name for name, query in calls if "减持" in query),
        "announcements": next(name for name, query in calls if "公司公告" in query),
    }
    assert by_marker == {
        "latest": "ProviderA",
        "market": "ProviderB",
        "risk": "ProviderA",
        "announcements": "ProviderB",
    }
