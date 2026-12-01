# -*- coding: utf-8 -*-
"""OpenAI 兼容 SSE 流式工具调用 — 移植自 TSP assistant/streaming.py。

复用 DSA 已配置的 API Key / Base URL / Model (config.py), 自行驱动
stream=True + tools= 的对话: 文本 delta 逐段产出, 同一个流里累积
tool_calls 分片, 流结束时统一返回本轮结果, 由 chat_service 决定是否
执行工具并进入下一轮。

输出为归一化事件流:
- {"type":"text","delta":str}
- {"type":"round_end","tool_calls":[...],"finish_reason":str,"reasoning_content"?}
"""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Sequence
from typing import Any

from openai import AsyncOpenAI

from src.assistant import config as ai_config

# 部分推理型模型把整段预算花在 reasoning_content 上, 以 length 结束。
_LENGTH_FINISH_REASONS = {"length", "max_tokens", "max_output_tokens"}


class _ThinkStripper:
    """流式剥离 <think>...</think> 推理块(MiniMax-M3 等把思考混入 content)。

    标签可能跨 SSE chunk 拆分, 故保留尾部可能是标签前缀的若干字符,
    下一 chunk 拼接后再判定; 推理内容不推给前端。
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self.buf = ""
        self.in_think = False

    def feed(self, chunk: str) -> str:
        self.buf += chunk
        out: list[str] = []
        while True:
            if self.in_think:
                idx = self.buf.find(self._CLOSE)
                if idx < 0:
                    self.buf = self._keep_prefix(self._CLOSE)
                    break
                self.buf = self.buf[idx + len(self._CLOSE):]
                self.in_think = False
                continue
            idx = self.buf.find(self._OPEN)
            if idx < 0:
                cut = len(self.buf) - len(self._keep_prefix(self._OPEN))
                if cut > 0:
                    out.append(self.buf[:cut])
                    self.buf = self.buf[cut:]
                break
            if idx > 0:
                out.append(self.buf[:idx])
            self.buf = self.buf[idx + len(self._OPEN):]
            self.in_think = True
        return "".join(out)

    def _keep_prefix(self, tag: str) -> str:
        for size in range(min(len(tag) - 1, len(self.buf)), 0, -1):
            if self.buf.endswith(tag[:size]):
                return self.buf[-size:]
        return ""

    def flush(self) -> str:
        if self.in_think:
            self.buf = ""
            return ""
        rest, self.buf = self.buf, ""
        return rest


def prepare_tool_messages(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """兼容网关的消息归一化: 剔除空 content 的 assistant 消息, 保留 tool_calls。

    MiniMax/多数 OpenAI 兼容网关要求 assistant 消息在带 tool_calls 时
    content 可缺省; 这里只做保守清洗, 不改写参数语义。
    """
    out: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        if item.get("role") == "assistant" and not item.get("content") and not item.get("tool_calls"):
            continue
        out.append(item)
    return out


def _build_kwargs(temperature: float | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if temperature is not None:
        kwargs["temperature"] = temperature
    return kwargs


def _retry_kwargs(exc: Exception, kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """400 明确拒绝某个可选参数时移除后重试(流尚未开始, 安全), 一次一个。"""
    status = getattr(exc, "status_code", None)
    if status != 400:
        return None
    text = f"{getattr(exc, 'body', '')} {exc}".lower()
    if "temperature" in kwargs and "temperature" in text:
        retry = dict(kwargs)
        retry.pop("temperature")
        return retry
    return None


def _client(timeout: float) -> AsyncOpenAI:
    key = ai_config.ai_api_key()
    if not key:
        raise RuntimeError("AI API Key 未配置, 请在 DSA 配置中设置 LLM 凭据")
    params: dict[str, Any] = {
        "api_key": key,
        "timeout": timeout,
        "max_retries": 2,
    }
    base = ai_config.normalize_base_url(ai_config.ai_base_url())
    if base:
        params["base_url"] = base
    return AsyncOpenAI(**params)


async def stream_openai_round(
    messages: Sequence[dict[str, Any]],
    tools: Sequence[dict[str, Any]],
    *,
    temperature: float | None = 0.3,
    timeout: float | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """执行一轮流式补全: yield 文本 delta, 最后 yield 一个 round_end 事件。"""
    client = _client(timeout or ai_config.llm_timeout())
    model = ai_config.current_ai_model()
    kwargs = _build_kwargs(temperature)
    kwargs["tools"] = list(tools)
    req_messages = prepare_tool_messages(messages)

    while True:
        try:
            stream = await client.chat.completions.create(
                model=model,
                messages=req_messages,
                stream=True,
                **kwargs,
            )
            break
        except Exception as exc:
            retry = _retry_kwargs(exc, kwargs)
            if retry is not None:
                kwargs = retry
                continue
            raise

    content_seen = False
    reasoning_seen = False
    reasoning_parts: list[str] = []
    reasoning_field_seen = False
    finish_reason = ""
    calls: dict[int, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    stripper = _ThinkStripper()

    try:
        async for chunk in stream:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            choice = choices[0]
            reason = getattr(choice, "finish_reason", None)
            if reason:
                finish_reason = str(reason)
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue

            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning is not None:
                reasoning_field_seen = True
            if reasoning:
                reasoning_seen = True
                reasoning_parts.append(str(reasoning))

            text = getattr(delta, "content", None)
            if text:
                visible = stripper.feed(str(text))
                if visible:
                    content_seen = True
                    yield {"type": "text", "delta": visible}

            for tc in getattr(delta, "tool_calls", None) or []:
                idx = int(getattr(tc, "index", 0) or 0)
                tc_id = str(getattr(tc, "id", None) or "")
                entry = calls.get(idx)
                # 部分兼容网关把并行调用逐个整条下发且 index 相同, 靠 id 区分。
                if entry is None or (tc_id and entry["id"] and tc_id != entry["id"]):
                    entry = {"id": "", "name": "", "arguments": ""}
                    calls[idx] = entry
                    ordered.append(entry)
                if tc_id:
                    entry["id"] = tc_id
                extra = getattr(tc, "extra_content", None)
                if extra and "extra_content" not in entry:
                    entry["extra_content"] = extra
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        entry["name"] += str(fn.name)
                    if getattr(fn, "arguments", None):
                        entry["arguments"] += str(fn.arguments)
    finally:
        close = getattr(stream, "close", None)
        if close is not None:
            try:
                if inspect.iscoroutinefunction(close):
                    await close()
                else:
                    await asyncio.to_thread(close)
            except Exception:
                pass

    tail = stripper.flush()
    if tail:
        content_seen = True
        yield {"type": "text", "delta": tail}

    if calls:
        end: dict[str, Any] = {
            "type": "round_end",
            "tool_calls": ordered,
            "finish_reason": finish_reason,
        }
        if reasoning_field_seen:
            end["reasoning_content"] = "".join(reasoning_parts)
        yield end
        return

    if finish_reason in _LENGTH_FINISH_REASONS:
        raise RuntimeError("AI 输出达到长度上限, 内容不完整; 请提高输出 Token 上限后重试")
    if not content_seen:
        if reasoning_seen:
            raise RuntimeError("AI 仅返回推理内容, 未生成正文; 请检查模型配置或改用非推理模型")
        raise RuntimeError("AI 服务未返回正文内容; 请检查模型配置或稍后重试")
    end = {"type": "round_end", "tool_calls": [], "finish_reason": finish_reason}
    if reasoning_field_seen:
        end["reasoning_content"] = "".join(reasoning_parts)
    yield end
