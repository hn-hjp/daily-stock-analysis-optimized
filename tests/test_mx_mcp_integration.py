from concurrent.futures import ThreadPoolExecutor
import time

from src.agent.factory import _build_tool_registry
from src.agent.tools.miaoxiang_mcp_tools import ALL_MIAOXIANG_MCP_TOOLS, get_miaoxiang_mcp_tools
from src.services.mx_mcp_client import MxMcpClient, MxMcpSettings, resolve_mx_mcp_settings


class _FakeConfig:
    em_api_key = "em_test_key"
    mx_mcp_enabled = True
    mx_mcp_url = "https://mxapi.eastmoney.com/mxds/mcp"
    mx_mcp_timeout_seconds = 60.0


def test_settings_resolve_and_disable_without_key():
    assert resolve_mx_mcp_settings(_FakeConfig()).available is True
    assert resolve_mx_mcp_settings(object()).available is False
    assert get_miaoxiang_mcp_tools(object()) == []


def test_tool_registry_registers_miaoxiang_tools_only_when_configured():
    registry = _build_tool_registry({}, config=_FakeConfig())
    names = {tool.name for tool in ALL_MIAOXIANG_MCP_TOOLS}
    assert len(ALL_MIAOXIANG_MCP_TOOLS) == 12
    assert names.issubset(set(registry.list_names()))
    assert registry.get("mx_finance_search_news") is not None
    assert registry.get("mx_finance_search_notice") is not None

    plain_registry = _build_tool_registry({}, config=object())
    assert "mx_finance_search_news" not in plain_registry.list_names()


def test_mcp_client_reports_unavailable_without_key():
    client = MxMcpClient(MxMcpSettings(api_key="", enabled=True))
    result = client.call_tool("mx_finance_search_news", {"query": "贵州茅台"})
    assert result["ok"] is False
    assert result["error"] == "mx_mcp_unavailable"


def test_search_tool_normalizes_arguments(monkeypatch):
    captured = {}

    def fake_call(tool_name, arguments):
        captured.update({"tool": tool_name, "arguments": arguments})
        return {"ok": True, "tool": tool_name, "data": {"items": []}}

    monkeypatch.setattr(
        "src.agent.tools.miaoxiang_mcp_tools.get_mx_mcp_client",
        lambda: type("Client", (), {"call_tool": staticmethod(fake_call)})(),
    )
    tool = next(t for t in ALL_MIAOXIANG_MCP_TOOLS if t.name == "mx_finance_search_news")
    result = tool.handler(query=" 贵州茅台最新研报 ", size=200, chunkType="DOC")
    assert result["ok"] is True
    assert captured["arguments"] == {"query": "贵州茅台最新研报", "size": 100, "chunkType": "doc"}


def test_search_service_provider_maps_miaoxiang_table(monkeypatch):
    from src.search_service import MiaoxiangMcpNewsProvider

    payload = {
        "ok": True,
        "tool": "mx_finance_search_news",
        "data": {
            "data": [
                {
                    "columns": ["标题", "摘要", "发布时间", "来源", "跳转链接"],
                    "items": [
                        ["贵州茅台分红公告解读", "现金分红方案落地", "2026-11-30 10:00:00", "妙想", "https://example.com/a"],
                        ["白酒行业周报", "渠道库存改善", "2026-11-29 09:00:00", "妙想", "https://example.com/b"],
                    ],
                }
            ]
        },
    }

    monkeypatch.setattr(
        "src.services.mx_mcp_client.get_mx_mcp_client",
        lambda: type("Client", (), {"call_tool": staticmethod(lambda *_: payload)})(),
    )
    provider = MiaoxiangMcpNewsProvider(MxMcpSettings(api_key="em_test_key"))
    response = provider.search("贵州茅台 600519 股票 最新消息", max_results=2)
    assert response.success is True
    assert response.provider == "MiaoxiangMCPNews"
    assert [r.title for r in response.results] == ["贵州茅台分红公告解读", "白酒行业周报"]
    assert response.results[0].source == "妙想"
    assert response.results[0].published_date == "2026-11-30 10:00:00"


def test_mcp_cache_reuses_identical_tool_call(monkeypatch):
    client = MxMcpClient(MxMcpSettings(api_key="em_test_key", cache_ttl_seconds=300))
    calls = []

    def fake_run(tool_name, arguments, timeout):
        calls.append((tool_name, dict(arguments)))
        return {"ok": True, "tool": tool_name, "data": {"query": arguments["query"]}}

    monkeypatch.setattr(client, "_run_call", fake_run)
    first = client.call_tool("mx_finance_search_news", {"query": "贵州茅台", "size": 3})
    second = client.call_tool("mx_finance_search_news", {"size": 3, "query": "贵州茅台"})
    assert first["ok"] is True and second["ok"] is True
    assert len(calls) == 1

    client.call_tool("mx_finance_search_news", {"query": "五粮液", "size": 3})
    assert len(calls) == 2


def test_mcp_cache_can_be_disabled(monkeypatch):
    client = MxMcpClient(MxMcpSettings(api_key="em_test_key", cache_ttl_seconds=0))
    calls = []

    def fake_run(tool_name, arguments, timeout):
        calls.append(dict(arguments))
        return {"ok": True, "tool": tool_name, "data": {}}

    monkeypatch.setattr(client, "_run_call", fake_run)
    client.call_tool("mx_finance_search_news", {"query": "贵州茅台"})
    client.call_tool("mx_finance_search_news", {"query": "贵州茅台"})
    assert len(calls) == 2


def test_mcp_cache_does_not_store_failures(monkeypatch):
    client = MxMcpClient(MxMcpSettings(api_key="em_test_key", cache_ttl_seconds=300))
    calls = []

    def fake_run(tool_name, arguments, timeout):
        calls.append(dict(arguments))
        return {"ok": False, "error": "temporary", "tool": tool_name}

    monkeypatch.setattr(client, "_run_call", fake_run)
    client.call_tool("mx_finance_search_news", {"query": "贵州茅台"})
    client.call_tool("mx_finance_search_news", {"query": "贵州茅台"})
    assert len(calls) == 2


def test_mcp_cache_coalesces_concurrent_identical_calls(monkeypatch):
    client = MxMcpClient(MxMcpSettings(api_key="em_test_key", cache_ttl_seconds=300))
    calls = []

    def fake_run(tool_name, arguments, timeout):
        calls.append(dict(arguments))
        time.sleep(0.25)
        return {"ok": True, "tool": tool_name, "data": {"rows": 1}}

    monkeypatch.setattr(client, "_run_call", fake_run)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda _: client.call_tool("mx_finance_search_news", {"query": "贵州茅台"}),
                range(6),
            )
        )
    assert all(result["ok"] for result in results)
    assert len(calls) == 1
