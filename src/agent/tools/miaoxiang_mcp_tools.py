# -*- coding: utf-8 -*-
"""DSA agent tools backed by the Eastmoney Miaoxiang MCP server."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolPolicy
from src.services.mx_mcp_client import get_mx_mcp_client, resolve_mx_mcp_settings

logger = logging.getLogger(__name__)

_MX_READ_POLICY = ToolPolicy.declared(
    read_only=True,
    side_effects=["network_read"],
    permissions=["mx:read"],
    cancellation_safe=False,
    supported_asset_types=("stock", "index", "fund", "bond"),
)


def _call_mx(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return get_mx_mcp_client().call_tool(tool_name, arguments)


def _query_handler(tool_name: str) -> Callable[..., Dict[str, Any]]:
    def handler(query: str, **_: Any) -> Dict[str, Any]:
        text = str(query or "").strip()
        if not text:
            return {"ok": False, "error": "empty_query", "message": "query must be non-empty"}
        return _call_mx(tool_name, {"query": text})

    return handler


def _search_handler(tool_name: str) -> Callable[..., Dict[str, Any]]:
    def handler(
        query: str,
        size: Optional[int] = None,
        chunkType: Optional[str] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        text = str(query or "").strip()
        if not text:
            return {"ok": False, "error": "empty_query", "message": "query must be non-empty"}
        args: Dict[str, Any] = {"query": text}
        if size is not None:
            args["size"] = max(1, min(int(size), 100))
        if chunkType is not None:
            normalized = str(chunkType).strip().lower()
            if normalized in {"chunk", "doc"}:
                args["chunkType"] = normalized
        return _call_mx(tool_name, args)

    return handler


def _tool(
    name: str,
    description: str,
    *,
    category: str = "data",
    search: bool = False,
    timeout_seconds: float = 90.0,
) -> ToolDefinition:
    parameters = [
        ToolParameter(
            name="query",
            type="string",
            description=(
                "新闻/公告自然语言检索问句，建议包含标的或主题、关注事项和时间范围"
                if search
                else "自然语言查询问句，需明确标的/指标、时间范围和所需维度"
            ),
        )
    ]
    if search:
        parameters.extend(
            [
                ToolParameter(
                    name="size",
                    type="integer",
                    description="返回文件数量，1-100，默认由服务端决定",
                    required=False,
                ),
                ToolParameter(
                    name="chunkType",
                    type="string",
                    description="chunk 返回命中片段，doc 返回正文",
                    required=False,
                    enum=["chunk", "doc"],
                ),
            ]
        )

    handler = _search_handler(name) if search else _query_handler(name)
    return ToolDefinition(
        name=name,
        description=f"[妙想MCP] {description}",
        parameters=parameters,
        handler=handler,
        category=category,
        policy=_MX_READ_POLICY,
        timeout_seconds=timeout_seconds,
    )


ALL_MIAOXIANG_MCP_TOOLS: List[ToolDefinition] = [
    _tool(
        "mx_ashare_finance_data",
        "查询 A 股股票基本资料、行情与技术指标、财务估值、股本股东、公司事件和量化风险指标。"
        "支持多标的自然语言查询，例如“格力电器上市时间与最近5日涨跌幅、换手率”。",
    ),
    _tool(
        "mx_bond_finance_data",
        "查询债券基本信息、发行兑付、行情估值、久期/凸性、发债主体财务、评级与可转债条款。",
    ),
    _tool(
        "mx_comprehensive_finance_data",
        "跨市场或无法确定品种时使用，覆盖期货、期权、境外股票、企业发行人、非上市公司等综合金融数据。",
    ),
    _tool(
        "mx_finance_search_news",
        "东方财富新闻资讯片段检索，覆盖个股、行业、板块、指数、宏观策略、研报观点、评级、目标价、"
        "盈利预测与风险提示。默认返回命中片段，doc 可返回正文。",
        category="search",
        search=True,
    ),
    _tool(
        "mx_finance_search_notice",
        "搜索上市公司、基金、债券、港美股及交易所公告和监管披露，支持定期报告、临时公告、"
        "并购重组、分红、减持、问询函等主题。默认返回命中片段，doc 可返回正文。",
        category="search",
        search=True,
    ),
    _tool(
        "mx_fund_finance_data",
        "查询基金基本资料、净值与业绩、排名、财务分红、份额持有人、资产配置、持仓和基金公司指标。",
    ),
    _tool(
        "mx_hk_finance_data",
        "查询港股基本资料、股本股东、行情技术指标、量化风险、财务三表、估值预测及 IPO/回购/分红事件。",
    ),
    _tool(
        "mx_index_block_finance_data",
        "查询指数、行业/概念/市场板块的行情、技术指标、财务估值及成分股聚合指标。",
    ),
    _tool(
        "mx_macro_data",
        "查询全球与中国宏观经济、区域经济、行业景气及大宗商品量价数据，如 GDP、CPI、PPI、M2、"
        "社融、进出口、碳酸锂、原油、铜等。",
    ),
    _tool(
        "mx_stock_kline_chart",
        "返回沪深京港美股票 K 线图所需的行情数据（quotes/errors/fetchedAt），供支持的客户端展示图表；"
        "本接口不直接返回图片文件。",
        category="analysis",
    ),
    _tool(
        "mx_stocks_screener",
        "按自然语言条件筛选 A 股、港股、美股、基金、ETF、基金经理、可转债、期货、板块或指数。"
        "每次 query 只能覆盖单一品种。",
        category="analysis",
        timeout_seconds=120.0,
    ),
    _tool(
        "mx_us_finance_data",
        "查询美股证券与公司资料、股本股东、行情技术指标、量化风险、财务三表、估值预测及公司事件。",
    ),
]


def get_miaoxiang_mcp_tools(config: Any = None) -> List[ToolDefinition]:
    """Return Miaoxiang tools only when the MCP credential is configured."""
    settings = resolve_mx_mcp_settings(config)
    if not settings.available:
        return []
    return list(ALL_MIAOXIANG_MCP_TOOLS)
