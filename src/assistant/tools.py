# -*- coding: utf-8 -*-
"""AI 助手工具层 — 移植 TSP 的「页面能力工具」设计并适配 DSA。

工具集由三部分构成, 覆盖 DSA 全部页面与功能:
1) DSA 原生 ToolRegistry 全部结构化工具(行情/日线/分析/组合/市场/搜索/回测/外汇宏观)。
2) dsa_api_catalog + dsa_api: 按 DSA 自身 OpenAPI 目录调用任意后端接口,
   使结构化工具未覆盖的页面功能(自选、告警、决策信号、筛选、数据中心、
   用量、设置等)同样可被助手查询与操作。
3) list_dsa_pages + navigate_page: 页面清单与前端导航。

契约与 TSP 一致: {"ok": bool, "result"|"error"}; 返回体有界、JSON 可序列化。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from src.assistant.prompt import DSA_PAGES
from src.services.screening import custom_strategy_store
from src.services.screening.custom_strategy_store import StrategyStoreError
from src.services.screening.strategy import list_strategies, validate_strategy_text

# ----------------------------------------------------------------
# 快捷指令(空会话页分组展示)
# ----------------------------------------------------------------
QUICK_SUGGESTS: list[dict[str, str]] = [
    {"id": "home-overview", "group": "看板与行情", "label": "今天市场怎么样？",
     "prompt": "帮我看看今天的市场总览: 主要指数涨跌、成交额、市场情绪与领涨板块, 简要总结主线。"},
    {"id": "watchlist-check", "group": "看板与行情", "label": "我的自选表现如何",
     "prompt": "查一下我的自选股列表, 按今日涨跌幅排序, 标出表现最好和最差的, 并简要点评。"},
    {"id": "stock-analyze", "group": "看板与行情", "label": "分析一只个股",
     "prompt": "帮我分析 600519: 结合实时行情与近期日线, 给出趋势状态、关键价位和量价特征。"},
    {"id": "portfolio-check", "group": "组合与信号", "label": "我的持仓组合怎么样",
     "prompt": "查看我的持仓组合快照, 说明持仓分布、盈亏与需要注意的风险。"},
    {"id": "signals-check", "group": "组合与信号", "label": "最近有哪些决策信号",
     "prompt": "查一下最近的决策信号, 按时间列出重要的几条并说明含义。"},
    {"id": "alerts-check", "group": "组合与信号", "label": "告警有什么动静",
     "prompt": "看看当前有哪些告警规则、监控是否在运行、最近有没有触发记录。"},
    {"id": "screening-run", "group": "策略与回测", "label": "帮我做一次智能选股",
     "prompt": "先用接口目录确认智能选股的可用接口, 再帮我跑一次条件筛选并总结排在前面的标的。"},
    {"id": "screening-new-strategy", "group": "策略与回测", "label": "新建一个选股策略",
     "prompt": "我想新增一个自定义选股策略: 你先了解现有策略的筛选条件与因子权重, 再按我的偏好生成策略 YAML, 校验通过后保存为自定义策略。"},
    {"id": "backtest-check", "group": "策略与回测", "label": "回测结果怎么样",
     "prompt": "查看最近的回测任务与结果, 对比收益、回撤、胜率并给出解读。"},
    {"id": "data-health", "group": "数据与系统", "label": "数据是最新的吗",
     "prompt": "检查本地数据覆盖与数据源状态, 告诉我数据停留在哪个交易日、有没有缺口。"},
    {"id": "usage-check", "group": "数据与系统", "label": "模型用量统计",
     "prompt": "看看最近的 Token 用量与费用统计, 简要说明主要消耗来源。"},
    {"id": "open-settings", "group": "数据与系统", "label": "打开系统设置",
     "prompt": "带我去系统设置页, 并说明当前 AI 模型通道配置。"},
]


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


# Minimal loadable strategy YAML shown to the model as a starting template.
_STRATEGY_YAML_TEMPLATE = """\
name: my_custom_strategy
display_name: 自定义策略名
description: 一句话说明选股逻辑
version: "1.0"
category: value
tags: [custom]
style:
  risk_profile: defensive
screening:
  enabled: true
  market_scope: [cn]
  hard_filters:
    exclude_st: true
    amount_min: 50000000
    pe_ttm_min: 0
    pe_ttm_max: 20
  tech_weight: 0.2
  factor_weights:
    value: 0.3
    stability: 0.2
    liquidity: 0.15
    momentum: 0.15
    activity: 0.1
    reversal: 0.05
    size: 0.05
  max_output: 5
"""


def _extra_tool_schemas() -> list[dict[str, Any]]:
    return [
        _schema(
            "dsa_api_catalog",
            "列出 DSA 后端 OpenAPI 的全部接口(按 tag 分组), 用于发现结构化工具未覆盖的页面功能。"
            "不传 tag 只返回分组清单与数量; 传 tag 返回该组每个接口的 method/path/summary。"
            "需要调用任何 DSA 接口前先用它核对真实路径, 不要凭印象编造。",
            {"tag": {"type": "string", "description": "OpenAPI tag 名称, 如 stocks / portfolio / alerts; 不传则只列分组"}},
            [],
        ),
        _schema(
            "dsa_api",
            "调用 DSA 自身后端接口, 覆盖全部页面功能(自选、组合、告警、决策信号、筛选、回测、"
            "数据中心、用量、设置、分析、历史等)。path 必须以 /api/v1/ 开头, 先用 dsa_api_catalog 核对。"
            "GET 只读; POST/PUT/PATCH/DELETE 会改动本地数据或触发任务。",
            {
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"], "description": "默认 GET"},
                "path": {"type": "string", "description": "接口路径, 如 /api/v1/portfolio/positions"},
                "query": {"type": "object", "description": "URL 查询参数(可选)"},
                "body": {"type": "object", "description": "JSON 请求体(仅非 GET, 可选)"},
            },
            ["path"],
        ),
        _schema(
            "manage_screening_strategy",
            "管理用户自定义选股策略(YAML 驱动)。"
            "action=list 只读列出已有自定义策略; validate 只校验 YAML 不落盘; "
            "create 校验通过后新建并保存; update 按 name 覆盖已有自定义策略; delete 删除自定义策略。"
            "内置策略受保护, 不可覆盖/编辑/删除。"
            "策略 ID(name) 须小写字母开头, 仅含小写字母/数字/下划线, 长度 2–64。"
            "category 取值: framework/income/momentum/quality/reversal/trend/value; "
            "factor_weights 合法键: value/stability/liquidity/momentum/activity/reversal/size。"
            "生成前可先用 action=list 查看已有策略避免重名。最小 YAML 模板:\n" + _STRATEGY_YAML_TEMPLATE,
            {
                "action": {"type": "string", "enum": ["list", "validate", "create", "update", "delete"],
                           "description": "操作类型; list/validate 只读, create/update/delete 写操作"},
                "name": {"type": "string", "description": "策略 ID; update/delete 时必填, 须与 YAML 内 name 一致"},
                "yaml": {"type": "string", "description": "完整策略 YAML 文本; validate/create/update 时必填"},
            },
            ["action"],
        ),
        _schema(
            "list_dsa_pages",
            "列出 DSA 全部前端页面(路径、名称、功能), 用于回答「有哪些页面」或确定导航目标。",
            {},
            [],
        ),
        _schema(
            "navigate_page",
            "把用户带到 DSA 的指定页面(前端收到结果后跳转)。用户说「打开/带我去/看看某页」时使用。",
            {"path": {"type": "string", "description": "页面路径, 取自 list_dsa_pages"}},
            ["path"],
        ),
    ]


def native_tool_schemas() -> list[dict[str, Any]]:
    """DSA 原生工具注册表(OpenAI tools 格式); 导入失败时降级为空, 不阻断助手。"""
    try:
        from src.agent.factory import get_tool_registry

        return list(get_tool_registry().to_openai_tools())
    except Exception:  # noqa: BLE001
        return []


def build_tool_schemas() -> list[dict[str, Any]]:
    return [*native_tool_schemas(), *_extra_tool_schemas()]


@dataclass
class ToolContext:
    request: Any
    cookie: str
    inner_base: str

    @classmethod
    def build(cls, request: Any) -> "ToolContext":
        port = (
            (os.getenv("WEBUI_PORT") or "").strip()
            or (os.getenv("API_PORT") or "").strip()
            or (str(request.url.port) if request.url.port else "")
            or "8000"
        )
        return cls(
            request=request,
            cookie=request.headers.get("cookie", "") or "",
            inner_base=f"http://127.0.0.1:{port}",
        )


# ----------------------------------------------------------------
# 结果清洗: 保证 JSON 可序列化且有界
# ----------------------------------------------------------------
def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "…"
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 4) if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return round(float(value), 4)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _clean(v, depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v, depth + 1) for v in list(value)[:60]]
    return str(value)[:500]


def _bounded(payload: Any, max_chars: int = 16000) -> Any:
    cleaned = _clean(payload)
    text = json.dumps(cleaned, ensure_ascii=False)
    if len(text) <= max_chars:
        return cleaned
    return {"_truncated": True, "preview": text[:max_chars]}


def _openapi_catalog(request: Any, tag: str | None) -> dict[str, Any]:
    try:
        spec = request.app.openapi()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"OpenAPI 不可用: {exc}"}
    groups: dict[str, list[dict[str, str]]] = {}
    for path, operations in (spec.get("paths") or {}).items():
        for method, operation in (operations or {}).items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            tags = (operation.get("tags") or ["default"])
            for name in tags:
                groups.setdefault(str(name), []).append({
                    "method": method.upper(),
                    "path": str(path),
                    "summary": str(operation.get("summary") or operation.get("operationId") or "")[:120],
                })
    if not tag:
        return {"ok": True, "result": {
            "tags": [{"tag": k, "count": len(v)} for k, v in sorted(groups.items())],
            "hint": "传 tag 参数可查看该分组下的具体 method/path/summary。",
        }}
    matched = [k for k in groups if tag.lower() in k.lower()]
    if not matched:
        return {"ok": True, "result": {"tag": tag, "paths": [], "hint": "未找到该分组, 可用 dsa_api_catalog 不传 tag 查看全部分组。"}}
    items: list[dict[str, str]] = []
    for key in matched:
        items.extend(groups[key][:80])
    return {"ok": True, "result": {"tag": tag, "matched_tags": matched, "paths": items[:120]}}


_BLOCKED_PATH_PARTS = ("/auth/password", "/auth/logout", "/auth/login", "/system/secret")


async def _call_dsa_api(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    method = str(args.get("method") or "GET").upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        return {"ok": False, "error": f"不支持的 method: {method}"}
    path = str(args.get("path") or "").strip()
    if not path.startswith("/api/v1/"):
        return {"ok": False, "error": "path 必须以 /api/v1/ 开头"}
    if ".." in path or path.startswith("//") or "\n" in path:
        return {"ok": False, "error": "非法路径"}
    if any(part in path for part in _BLOCKED_PATH_PARTS):
        return {"ok": False, "error": "该接口涉及凭据/会话, 已禁用助手调用"}
    query = args.get("query") if isinstance(args.get("query"), dict) else None
    body = args.get("body") if isinstance(args.get("body"), dict) else None
    headers = {"Accept": "application/json"}
    if ctx.cookie:
        headers["Cookie"] = ctx.cookie
    url = ctx.inner_base + path
    try:
        async with httpx.AsyncClient(timeout=45.0, follow_redirects=False) as client:
            response = await client.request(
                method, url, params=query or None,
                json=body if method != "GET" and body is not None else None,
                headers=headers,
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"内部接口调用失败: {type(exc).__name__}: {exc}"}
    try:
        data = response.json()
    except Exception:
        data = response.text[:2000]
    return {
        "ok": 200 <= response.status_code < 300,
        "result": {
            "status": response.status_code,
            "path": path,
            "method": method,
            "data": _bounded(data),
        } if 200 <= response.status_code < 300 else {
            "status": response.status_code,
            "path": path,
            "method": method,
            "error": _bounded(data),
        },
    }


def _execute_native(name: str, args: dict[str, Any]) -> Any:
    from src.agent.factory import get_tool_registry

    registry = get_tool_registry()
    return registry.execute(name, **dict(args or {}))


def _manage_screening_strategy(args: dict[str, Any]) -> dict[str, Any]:
    """Process the screening-strategy management actions against the local store."""
    action = str(args.get("action") or "list").strip().lower()

    if action == "list":
        entries = [
            {
                "name": info.name,
                "display_name": info.display_name,
                "description": info.description,
                "category": info.category,
                "tags": list(info.tags),
            }
            for info in list_strategies()
            if info.source == "custom"
        ]
        return {"strategies": entries, "count": len(entries)}

    if action == "validate":
        result = validate_strategy_text(str(args.get("yaml") or ""))
        return {"ok": result["ok"], "issues": result["issues"], "strategy": result.get("strategy")}

    yaml_text = str(args.get("yaml") or "")
    if action == "create":
        entry = custom_strategy_store.create(yaml_text)
        return {"created": entry.name, "strategy": entry.to_dict()}
    if action == "update":
        entry = custom_strategy_store.update(str(args.get("name") or ""), yaml_text)
        return {"updated": entry.name, "strategy": entry.to_dict()}
    if action == "delete":
        name = str(args.get("name") or "")
        custom_strategy_store.delete(name)
        return {"deleted": name}

    return {"error": f"未知 action: {action}"}


async def execute_assistant_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    args = dict(args or {})
    try:
        if name == "dsa_api_catalog":
            return await asyncio.to_thread(_openapi_catalog, ctx.request, str(args.get("tag") or "").strip() or None)
        if name == "dsa_api":
            return await _call_dsa_api(args, ctx)
        if name == "manage_screening_strategy":
            try:
                result = await asyncio.to_thread(_manage_screening_strategy, args)
                return {"ok": True, "result": _bounded(result)}
            except StrategyStoreError as exc:
                return {"ok": False, "error": exc.message, "code": exc.code, "issues": exc.issues}
        if name == "list_dsa_pages":
            return {"ok": True, "result": {"pages": DSA_PAGES}}
        if name == "navigate_page":
            path = str(args.get("path") or "").strip()
            known = {p["path"]: p["name"] for p in DSA_PAGES}
            if path not in known:
                return {"ok": False, "error": f"未知页面 {path}; 可用 list_dsa_pages 查询"}
            return {"ok": True, "result": {"navigate": path, "page": known[path]}}
        # DSA 原生结构化工具(同步 handler, to_thread 防阻塞事件循环)
        result = await asyncio.to_thread(_execute_native, name, args)
        return {"ok": True, "result": _bounded(result)}
    except Exception as exc:  # noqa: BLE001 — 工具失败按契约回填给模型
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


_TOOL_LABELS: dict[str, str] = {
    "dsa_api_catalog": "查询接口目录",
    "dsa_api": "调用 DSA 接口",
    "manage_screening_strategy": "管理选股策略",
    "list_dsa_pages": "列出页面",
    "navigate_page": "页面导航",
}


def summarize_tool_result(name: str, payload: dict[str, Any]) -> str:
    ok = bool(payload.get("ok"))
    if not ok:
        base = str(payload.get("error") or "未知错误")[:160]
        issues = payload.get("issues") or []
        if isinstance(issues, list) and issues:
            errs = [
                str(issue.get("message")) for issue in issues
                if isinstance(issue, dict) and issue.get("severity") == "error"
            ]
            if errs:
                base += "；" + "；".join(errs[:3])
        return base
    result = payload.get("result")
    if name == "dsa_api_catalog" and isinstance(result, dict):
        if "tags" in result:
            return f"已列出 {len(result['tags'])} 个接口分组"
        return f"已返回 {len(result.get('paths') or [])} 个接口"
    if name == "dsa_api" and isinstance(result, dict):
        data = result.get("data")
        preview = json.dumps(data, ensure_ascii=False)[:120] if data is not None else ""
        return f"{result.get('method')} {result.get('path')} → {result.get('status')} {preview}"
    if name == "manage_screening_strategy" and isinstance(result, dict):
        if "strategies" in result:
            return f"已返回 {result.get('count', 0)} 个自定义策略"
        if "created" in result:
            return f"已保存自定义策略 {result['created']}"
        if "updated" in result:
            return f"已更新自定义策略 {result['updated']}"
        if "deleted" in result:
            return f"已删除自定义策略 {result['deleted']}"
        if "ok" in result:
            issues = result.get("issues") or []
            errs = [i for i in issues if isinstance(i, dict) and i.get("severity") == "error"]
            return "校验通过" if result["ok"] and not errs else f"校验未通过: {len(errs)} 个错误"
    if name == "navigate_page" and isinstance(result, dict):
        return f"已跳转到 {result.get('page')}"
    if name == "list_dsa_pages":
        return "已返回全部页面清单"
    preview = json.dumps(_clean(result), ensure_ascii=False)[:160]
    return f"{_TOOL_LABELS.get(name, name)} 完成: {preview}"
