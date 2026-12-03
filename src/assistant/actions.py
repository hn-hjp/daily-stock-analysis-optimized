# -*- coding: utf-8 -*-
"""AI 助手动作工具确认闸门 — 移植自 TSP assistant/actions.py。

默认按本机部署选择「免确认直接执行」; 用户在助手设置里关闭免确认后,
写操作会先弹出确认卡, 点「确认」才执行。拒绝/超时按工具错误契约回填
给模型, 模型据此改走文字建议而非重试。

实现: 进程内 PendingRegistry, call_id -> PendingAction(asyncio.Event)。
对话流(NDJSON)发出 action_confirm 事件后挂起等待; 前端确认卡 POST
/actions/{call_id}/decision 唤醒。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from src.assistant.config import default_auto_approve

# 每次对话的免确认开关(ContextVar 保证并发请求互不串扰)。
_auto_approve: ContextVar[bool] = ContextVar(
    "assistant_auto_approve", default=default_auto_approve()
)


def set_auto_approve(enabled: bool) -> None:
    _auto_approve.set(bool(enabled))


def auto_approve_enabled() -> bool:
    return bool(_auto_approve.get())


# 可能产生写副作用或重计算的工具名。
ACTION_TOOLS: frozenset[str] = frozenset({
    "dsa_api",
    "run_backtest",
    "manage_screening_strategy",
})

ACTION_META: dict[str, dict[str, str]] = {
    "dsa_api": {
        "label": "调用 DSA 写操作接口",
        "risk": "将按你指定的方法与参数改动 DSA 本地数据或触发任务",
    },
    "run_backtest": {
        "label": "运行策略回测",
        "risk": "将启动回测计算, 可能需要数秒到数十秒",
    },
    "manage_screening_strategy": {
        "label": "保存/修改/删除选股策略",
        "risk": "将在本地策略目录写入或删除自定义选股策略 YAML; 内置策略受保护不会被改动",
    },
}

_DECISION_TIMEOUT_S = 120.0
_MAX_PENDING = 100


def is_action_call(name: str, args: dict[str, Any] | None) -> bool:
    """该次调用是否需要确认(仅在关闭免确认时生效)。

    dsa_api 的 GET 是只读, 不弹卡; 非 GET 才视为写操作。
    """
    if name == "dsa_api":
        method = str((args or {}).get("method") or "GET").upper()
        return method != "GET"
    if name == "manage_screening_strategy":
        action = str((args or {}).get("action") or "list").strip().lower()
        return action in {"create", "update", "delete"}
    return name in ACTION_TOOLS


def is_read_only_call(name: str, args: dict[str, Any] | None) -> bool:
    return not is_action_call(name, args)


@dataclass
class PendingAction:
    call_id: str
    name: str
    args: dict[str, Any]
    created: float = field(default_factory=time.monotonic)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str | None = None


class PendingRegistry:
    def __init__(self, timeout_s: float = _DECISION_TIMEOUT_S) -> None:
        self.timeout_s = timeout_s
        self._pending: dict[str, PendingAction] = {}

    async def register(self, call_id: str, name: str, args: dict[str, Any]) -> PendingAction:
        action = PendingAction(call_id=call_id, name=name, args=dict(args or {}))
        self._sweep_expired()
        self._pending[call_id] = action
        overflow = len(self._pending) - _MAX_PENDING
        for stale_id in list(self._pending)[:max(overflow, 0)]:
            stale = self._pending.pop(stale_id)
            stale.decision = "expired"
            stale.event.set()
        return action

    async def resolve(self, call_id: str, approve: bool) -> PendingAction | None:
        action = self._pending.pop(call_id, None)
        if action is None:
            return None
        action.decision = "approved" if approve else "denied"
        action.event.set()
        return action

    async def await_decision(self, action: PendingAction) -> str:
        try:
            await asyncio.wait_for(action.event.wait(), timeout=self.timeout_s)
        except TimeoutError:
            self._pending.pop(action.call_id, None)
            return "expired"
        return action.decision or "denied"

    def _sweep_expired(self) -> None:
        now = time.monotonic()
        for stale_id in [k for k, v in self._pending.items() if now - v.created > self.timeout_s + 60]:
            del self._pending[stale_id]


registry = PendingRegistry()


def new_call_id() -> str:
    return uuid.uuid4().hex[:12]
