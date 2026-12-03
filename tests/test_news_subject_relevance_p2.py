# -*- coding: utf-8 -*-
"""P2: A-share structured source and subject-relevance gate."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.search_service import (  # noqa: E402
    AShareStructuredSearchProvider,
    SearchResponse,
    SearchResult,
    SearchService,
)
from src.services.run_diagnostics import build_run_diagnostic_summary  # noqa: E402


def test_structured_provider_requires_a_share_code() -> None:
    provider = AShareStructuredSearchProvider()

    response = provider.search("Apple latest news", max_results=3, days=3, stock_code="AAPL")

    assert response.success is False
    assert "six-digit" in response.error_message


def test_structured_provider_reads_akshare_rows(monkeypatch) -> None:
    frame = pd.DataFrame(
        {
            "关键词": ["600519"],
            "新闻标题": ["贵州茅台发布分红公告"],
            "新闻内容": ["贵州茅台 600519 公告"],
            "发布时间": [(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")],
            "文章来源": ["人民财讯"],
            "新闻链接": ["http://finance.eastmoney.com/a/1.html"],
        }
    )
    monkeypatch.setattr("akshare.stock_news_em", lambda symbol: frame)
    provider = AShareStructuredSearchProvider()

    response = provider.search(
        "贵州茅台 600519 公司公告",
        max_results=5,
        days=3,
        stock_code="600519",
        stock_name="贵州茅台",
    )

    assert response.success is True
    assert response.provider == "AkShareAShareNews"
    assert [item.title for item in response.results] == ["贵州茅台发布分红公告"]
    assert response.results[0].source == "人民财讯"
    assert response.results[0].relevance_category is None  # scoring stays in the shared pipeline


def test_subject_gate_drops_unrelated_tavily_hits() -> None:
    service = SearchService(news_subject_gate_enabled=True)
    relevant = SearchResult(
        title="贵州茅台 600519 发布分红公告",
        snippet="公司公告",
        url="http://finance.eastmoney.com/a/1.html",
        source="tavily.com",
    )
    unrelated = SearchResult(
        title="Kuber Resources Corp acquires EarthLabs",
        snippet="US company news",
        url="http://example.com/us-news",
        source="tavily.com",
    )
    response = SearchResponse(
        query="贵州茅台 600519 最新消息",
        results=[relevant, unrelated],
        provider="Tavily",
        success=True,
    )

    gated = service._apply_subject_relevance_gate(
        response,
        stock_code="600519",
        stock_name="贵州茅台",
        strict=True,
        log_scope="test:subject",
    )

    assert [item.title for item in gated.results] == [relevant.title]
    assert gated.success is True


def test_subject_gate_can_report_no_valid_results() -> None:
    service = SearchService(news_subject_gate_enabled=True)
    response = SearchResponse(
        query="301357 北方长龙 最新消息",
        results=[
            SearchResult(
                title="Kuber Resources Corp",
                snippet="unrelated US company",
                url="http://example.com/a",
                source="tavily.com",
            )
        ],
        provider="Tavily",
        success=True,
    )

    gated = service._apply_subject_relevance_gate(
        response,
        stock_code="301357",
        stock_name="北方长龙",
        strict=True,
        log_scope="test:subject",
    )

    assert gated.success is False
    assert gated.results == []
    assert "主体相关性" in gated.error_message


def test_run_diagnostics_distinguishes_not_searched_from_no_valid_results() -> None:
    no_valid = build_run_diagnostic_summary(
        context_snapshot={"news_search_status": "searched_no_valid_results", "news_result_count": 0},
        raw_result={"success": True},
        report_saved=True,
    )
    not_searched = build_run_diagnostic_summary(
        context_snapshot={"news_search_status": "not_searched"},
        raw_result={"success": True},
        report_saved=True,
    )

    assert no_valid["components"]["news"]["status"] == "degraded"
    assert "主体相关性门禁" in no_valid["components"]["news"]["message"]
    assert not_searched["components"]["news"]["status"] == "unknown"
    assert "未执行新闻检索" in not_searched["components"]["news"]["message"]
