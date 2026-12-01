# -*- coding: utf-8 -*-
"""DSA AI 助手模块 — 移植自 Tick Stock Panel (TSP) 的 AI 对话助手扩展。

设计原则与 TSP 一致: 完全解耦的自包含模块, 不修改 DSA 既有业务代码,
仅在 api/v1/router.py 注册一次路由。删除本目录即可整体卸载。

事件流协议 (NDJSON, 每行一个 JSON 对象)::

    {"type":"notice","message":"..."}                         历史截断等提示
    {"type":"tool_call","call_id","name","args"}              工具调用开始(足迹卡)
    {"type":"tool_result","call_id","name","ok","summary","elapsed_ms"}
    {"type":"action_confirm","call_id","name","label","risk","expires_in"}
    {"type":"delta","content":"..."}                          正文增量(逐字流式)
    {"type":"assistant_context","reasoning_content","reasoning_context"}
    {"type":"rounds_confirm","call_id","reached","expires_in"}
    {"type":"error","kind","message","hint?"}
    {"type":"done"}                                           本轮结束(含失败)
    {"type":"ping"}                                           心跳保活(空闲 >15s)

工具能力: DSA 原生 ToolRegistry 全部工具 + 覆盖全部页面/端点的通用 API 工具
+ 页面导航工具, 使助手在 DSA 任意页面都能查询和操作全站功能。
"""
from __future__ import annotations
