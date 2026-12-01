# -*- coding: utf-8 -*-
"""AI 助手对话编排 — 移植自 TSP assistant/chat_service.py。

无状态、NDJSON 事件流、SSE 逐字流式 + 有界工具循环。每轮以
stream=True + tools= 调用模型, 文本 delta 逐段推给前端; 模型请求工具时
执行并回填, 进入下一轮, 正文继续在同一个占位消息上追加。生成任务与
事件消费通过 asyncio.Queue 并行 — 用户在模型思考/取数期间就能看到足迹事件。

失败语义 fail-closed: 未配置或供应商协议失败时给 error 事件, 不做纯文本
降级; 工具执行错误按既有契约回填给模型继续。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from src.assistant import actions as assistant_actions
from src.assistant import config as ai_config
from src.assistant import tools as assistant_tools
from src.assistant.prompt import build_system_prompt
from src.assistant.streaming import stream_openai_round

_MAX_HISTORY_MESSAGES = 16
_SETTINGS_HINT = "/settings"


def _error_event(kind: str, message: str, hint: str = "") -> dict[str, str]:
    event = {"type": "error", "kind": kind, "message": message}
    if hint:
        event["hint"] = hint
    return event


def _classify_exception(exc: Exception) -> dict[str, str]:
    text = str(exc)
    if "API Key" in text and "未配置" in text:
        return _error_event("no_key", text, _SETTINGS_HINT)
    if "输入过长" in text or "上下文窗口" in text:
        return _error_event("input_too_long", f"{text} 可开启新对话或缩短提问后重试。")
    if "超时" in text or "Timeout" in exc.__class__.__name__ or "连接" in text or "Connection" in exc.__class__.__name__:
        return _error_event("network", "AI 服务连接或超时失败, 请稍后重试或检查模型 Base URL / 网络。")
    if "长度上限" in text:
        return _error_event("model", text)
    return _error_event("model", text or exc.__class__.__name__)


def _truncate_history(
    history: list[dict[str, str]], *, reasoning_context: str | None = None,
) -> tuple[list[dict[str, str]], bool]:
    clean: list[dict[str, str]] = []
    for item in history:
        if item.get("role") not in {"user", "assistant"} or not str(item.get("content") or "").strip():
            continue
        message: dict[str, str] = {"role": item["role"], "content": str(item["content"])}
        if (item["role"] == "assistant" and isinstance(item.get("reasoning_content"), str)
                and item.get("reasoning_context") in (None, reasoning_context)):
            message["reasoning_content"] = item["reasoning_content"]
        clean.append(message)
    if len(clean) <= _MAX_HISTORY_MESSAGES:
        return clean, False
    start = len(clean) - _MAX_HISTORY_MESSAGES
    while start < len(clean) and clean[start]["role"] != "user":
        start += 1
    if start >= len(clean):
        return clean[-1:], False
    return clean[start:], True


def _estimate_input_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        text = str(message.get("content") or "") + str(message.get("reasoning_content") or "")
        cjk = sum(1 for ch in text if "一" <= ch <= "鿿")
        total += cjk + (len(text) - cjk) // 4 + 1
    return max(1, total)


def _guard_input_budget(messages: list[dict[str, Any]]) -> None:
    window = ai_config.current_ai_context_window()
    if window <= 0:
        return
    reserve = ai_config.current_ai_max_output_tokens()
    estimated = _estimate_input_tokens(messages)
    if estimated + reserve > window:
        raise ValueError(
            f"输入过长: 估算输入约 {estimated} tokens, 加上输出预算 {reserve} tokens, "
            f"超过上下文窗口 {window}。请缩短输入或新开对话。"
        )


def _parse_tool_arguments(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _assistant_tool_call(call: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": call["id"],
        "type": "function",
        "function": {"name": call.get("name", ""), "arguments": call.get("arguments", "")},
    }
    if call.get("extra_content"):
        item["extra_content"] = call["extra_content"]
    return item


async def chat_stream(
    *,
    history: list[dict[str, str]],
    context: dict | None = None,
    request: Any = None,
    auto_approve: bool | None = None,
) -> AsyncIterator[str]:
    """执行一轮对话, 逐行 yield NDJSON 事件。"""
    assistant_actions.set_auto_approve(
        ai_config.default_auto_approve() if auto_approve is None else bool(auto_approve)
    )

    if not ai_config.ai_configured():
        yield _line(_error_event(
            "no_key",
            "AI 未配置: 请在 DSA 配置中设置 LLM 凭据(LLM_MINIMAX_API_KEY 等)。",
            _SETTINGS_HINT,
        ))
        yield _line({"type": "done"})
        return

    reasoning_context = ai_config.current_reasoning_context_key()
    truncated, was_truncated = _truncate_history(history, reasoning_context=reasoning_context)
    if not truncated:
        yield _line(_error_event("model", "对话历史为空, 请先输入问题。"))
        yield _line({"type": "done"})
        return

    if was_truncated:
        yield _line({"type": "notice", "message": f"对话较长, 已仅保留最近 {_MAX_HISTORY_MESSAGES // 2} 轮作为上下文。"})

    req_messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(context)},
        *truncated,
    ]
    schemas = assistant_tools.build_tool_schemas()
    tool_ctx = assistant_tools.ToolContext.build(request) if request is not None else None

    queue: asyncio.Queue = asyncio.Queue()
    sentinel: object = object()

    async def execute(name: str, args: dict[str, Any]) -> dict[str, Any]:
        call_id = assistant_actions.new_call_id()
        await queue.put({
            "type": "tool_call", "call_id": call_id, "name": name, "args": _compact_args(args),
        })
        started = time.monotonic()

        if (
            assistant_actions.is_action_call(name, args)
            and not assistant_actions.auto_approve_enabled()
        ):
            action = await assistant_actions.registry.register(call_id, name, args)
            meta = assistant_actions.ACTION_META.get(name, {"label": name, "risk": ""})
            await queue.put({
                "type": "action_confirm", "call_id": call_id, "name": name,
                "label": meta["label"], "risk": meta["risk"],
                "expires_in": int(assistant_actions.registry.timeout_s),
            })
            decision = await assistant_actions.registry.await_decision(action)
            if decision != "approved":
                denied = (
                    "用户已拒绝该操作, 未执行。不要重复尝试同一操作。"
                    if decision == "denied"
                    else f"确认超时({int(assistant_actions.registry.timeout_s)} 秒未确认), 未执行。"
                )
                result = {"ok": False, "error": denied}
                await queue.put({
                    "type": "tool_result", "call_id": call_id, "name": name, "ok": False,
                    "summary": assistant_tools.summarize_tool_result(name, result),
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                })
                return result

        if tool_ctx is None:
            result = {"ok": False, "error": "请求上下文不可用"}
        else:
            result = await assistant_tools.execute_assistant_tool(name, args, tool_ctx)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        event: dict[str, Any] = {
            "type": "tool_result", "call_id": call_id, "name": name,
            "ok": bool(result.get("ok")),
            "summary": assistant_tools.summarize_tool_result(name, result),
            "elapsed_ms": elapsed_ms,
        }
        inner = result.get("result")
        if isinstance(inner, dict) and inner.get("navigate"):
            event["navigate"] = inner["navigate"]
        await queue.put(event)
        return result

    async def run() -> None:
        try:
            text_seen = False
            tool_rounds = 0
            round_checkpoint = ai_config.current_ai_round_checkpoint()
            while True:
                _guard_input_budget(req_messages)
                round_text: list[str] = []
                tool_calls: list[dict[str, Any]] = []
                reasoning_content: str | None = None
                async for event in stream_openai_round(
                    req_messages, schemas, temperature=0.3, timeout=ai_config.llm_timeout(),
                ):
                    if event["type"] == "text":
                        round_text.append(event["delta"])
                        await queue.put({"type": "delta", "content": event["delta"]})
                    elif event["type"] == "round_end":
                        tool_calls = event.get("tool_calls") or []
                        reasoning_content = event.get("reasoning_content")

                if reasoning_content is not None:
                    await queue.put({
                        "type": "assistant_context",
                        "reasoning_content": reasoning_content,
                        "reasoning_context": reasoning_context,
                    })

                if not tool_calls:
                    if not round_text and not text_seen:
                        await queue.put(_error_event("model", "本轮未产出回答, 请重试。"))
                    return

                tool_rounds += 1
                if round_checkpoint and tool_rounds >= round_checkpoint:
                    checkpoint_id = assistant_actions.new_call_id()
                    action = await assistant_actions.registry.register(
                        checkpoint_id, "rounds_continue", {"reached": tool_rounds},
                    )
                    await queue.put({
                        "type": "rounds_confirm", "call_id": checkpoint_id,
                        "reached": tool_rounds,
                        "expires_in": int(assistant_actions.registry.timeout_s),
                    })
                    decision = await assistant_actions.registry.await_decision(action)
                    if decision != "approved":
                        await queue.put({
                            "type": "notice",
                            "message": f"已在 {tool_rounds} 轮工具调用的检查点停止本轮对话, 已生成的内容保留。",
                        })
                        return
                    tool_rounds = 0

                for call in tool_calls:
                    if not call.get("id"):
                        call["id"] = uuid.uuid4().hex[:8]

                assistant_message: dict[str, Any] = {
                    "role": "assistant",
                    "tool_calls": [_assistant_tool_call(call) for call in tool_calls],
                }
                if round_text:
                    assistant_message["content"] = "".join(round_text)
                    text_seen = True
                if reasoning_content is not None:
                    assistant_message["reasoning_content"] = reasoning_content
                req_messages.append(assistant_message)

                for call in tool_calls:
                    result = await execute(
                        str(call.get("name", "")),
                        _parse_tool_arguments(str(call.get("arguments") or "")),
                    )
                    req_messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, ensure_ascii=False),
                    })
        except Exception as exc:  # noqa: BLE001 — 单轮失败收敛为 error 事件
            await queue.put(_classify_exception(exc))
        finally:
            await queue.put({"type": "done"})
            await queue.put(sentinel)

    task = asyncio.create_task(run())
    try:
        while True:
            item = await queue.get()
            if item is sentinel:
                break
            yield _line(item)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def _compact_args(args: dict[str, Any]) -> dict[str, Any]:
    def compact(value: Any, depth: int = 0) -> Any:
        if isinstance(value, dict) and depth < 3:
            return {str(k): compact(v, depth + 1) for k, v in list(value.items())[:20]}
        if isinstance(value, (list, tuple)) and depth < 3:
            return [compact(v, depth + 1) for v in list(value)[:20]]
        if isinstance(value, (bool, int, float)):
            return value
        text = str(value)
        return text[:120] + "…" if len(text) > 120 else text

    return {str(k): compact(v) for k, v in args.items()}


def _line(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False)
