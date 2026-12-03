# 妙想 MX MCP Server 集成

DSA 通过 Streamable HTTP 连接东方财富妙想 MCP Server，并将其能力同时用于：

- DSA Agent 原生工具（可选调用）
- `SearchService.search_stock_news` 的新闻/公告数据源（优先于 AkShare 与通用搜索引擎）

## 配置

在项目根目录 `.env` 中配置：

```env
MX_MCP_ENABLED=true
MX_MCP_API_KEY=em_xxxxxxxx
MX_MCP_URL=https://mxapi.eastmoney.com/mxds/mcp
MX_MCP_TIMEOUT_SECONDS=60
MX_MCP_CACHE_TTL_SECONDS=300
```

兼容官方文档的 `EM_API_KEY`：`MX_MCP_API_KEY` 优先，未配置时回退到 `EM_API_KEY`。

`MX_MCP_API_KEY` 会作为 `em_api_key` 请求头发送。`.env` 已在 `.gitignore` 中，不应提交真实密钥。

## 性能优化

- **结果缓存**：默认基础 TTL 为 300 秒。资讯用基础值，公告 ×2、宏观 ×6，行情/财务 ×0.33，K 线 ×0.1。`MX_MCP_CACHE_TTL_SECONDS=0` 可关闭。
- **单飞合并**：相同工具与规范化参数并发请求只发起一次上游调用，其余请求复用结果。
- **只缓存成功**：错误、超时和降级结果不缓存，避免错误被放大。
- **有界 LRU**：最多 256 条结果，过期自动清理。
- **隔离调用**：每次上游调用使用独立工作线程与事件循环，避免与 DSA 同步工具执行器互相阻塞。

## 已注册的 Agent 工具

| 工具 | 用途 |
|---|---|
| `mx_ashare_finance_data` | A 股基本面、行情、财务估值、股东与风险指标 |
| `mx_bond_finance_data` | 债券与可转债 |
| `mx_comprehensive_finance_data` | 期货、期权、境外及非上市企业综合数据 |
| `mx_finance_search_news` | 新闻、研报观点、评级与目标价检索 |
| `mx_finance_search_notice` | 上市公司/基金/债券公告与监管披露检索 |
| `mx_fund_finance_data` | 基金资料、净值、持仓与基金经理指标 |
| `mx_hk_finance_data` | 港股数据 |
| `mx_index_block_finance_data` | 指数与行业/概念板块 |
| `mx_macro_data` | 宏观、区域、行业景气与大宗商品 |
| `mx_stock_kline_chart` | K 线图所需行情数据（quotes/errors/fetchedAt），不直接返回图片 |
| `mx_stocks_screener` | 自然语言选股/选基/选债/选板块 |
| `mx_us_finance_data` | 美股数据 |

工具在 `MX_MCP_ENABLED=true` 且密钥存在时注册；缺少 `mcp` Python 包或连接失败时，工具返回结构化错误，不影响 DSA 原有功能。

## 新闻链路

`MiaoxiangMcpNewsProvider` 位于 `src/search_service.py`，注册顺序在 `AkShareAShareNews` 与通用搜索之前。它会：

1. 在查询后追加 `最近 N 天`，确保返回结果符合 DSA 的新闻时效窗口；
2. 查询包含“公告/披露/问询/年报/季报/半年报”时自动改用 `mx_finance_search_notice`；
3. 将妙想的 `columns/items` 表格映射为 `SearchResult`；
4. 结果为空或调用失败时自动回退到 AkShare 或通用搜索引擎。

## 关键文件

- `src/services/mx_mcp_client.py`：Streamable HTTP 客户端、超时、图片内容落盘与错误降级
- `src/agent/tools/miaoxiang_mcp_tools.py`：MCP 工具到 DSA `ToolDefinition` 的适配
- `src/agent/factory.py`：按配置注册工具
- `src/search_service.py`：新闻/公告 provider
- `src/config.py` 与 `src/core/config_registry.py`：配置项
- `tests/test_mx_mcp_integration.py`：单元与映射测试

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_mx_mcp_integration.py -q
```

真实调用验证可通过 DSA 工具注册表执行：

```python
from src.config import get_config
from src.agent.factory import get_tool_registry

registry = get_tool_registry(get_config())
result = registry.get("mx_finance_search_news").handler(
    query="贵州茅台最新研报观点", size=2
)
```
