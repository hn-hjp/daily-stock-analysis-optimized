# -*- coding: utf-8 -*-
"""AI 助手 LLM 配置 — 复用 DSA 已配置的凭据, 不新增密钥文件。

优先级: ASSISTANT_* 专用覆盖 > DSA 现有通道配置(LLM_MINIMAX_*) >
通用 OpenAI 兼容配置(OPENAI_*/AI_*)。当前部署实测通道为 MiniMax-M3
(OpenAI 兼容协议, 支持 stream=True + tools=)。
"""
from __future__ import annotations

import os


def _env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def _first(value: str) -> str:
    """逗号分隔的模型列表取第一个。"""
    return value.split(",")[0].strip()


def _strip_provider_prefix(model: str) -> str:
    """litellm 的 'openai/MiniMax-M3' -> OpenAI SDK 的 'MiniMax-M3'。"""
    if "/" in model and model.split("/", 1)[0] in {
        "openai", "openai_compat", "deepseek", "gemini", "anthropic",
        "azure", "groq", "moonshot", "qwen", "minimax",
    }:
        return model.split("/", 1)[1]
    return model


def ai_api_key() -> str:
    return _env(
        "ASSISTANT_API_KEY",
        "LLM_MINIMAX_API_KEY",
        "OPENAI_API_KEY",
        "AI_API_KEY",
    )


def ai_base_url() -> str:
    return _env(
        "ASSISTANT_BASE_URL",
        "LLM_MINIMAX_BASE_URL",
        "OPENAI_API_BASE",
        "OPENAI_BASE_URL",
        "AI_BASE_URL",
    )


def ai_model() -> str:
    configured = _env(
        "ASSISTANT_MODEL",
        "LLM_MINIMAX_MODELS",
        "AI_MODEL",
        "LITELLM_MODEL",
        "OPENAI_MODEL",
    )
    return _strip_provider_prefix(_first(configured)) if configured else ""


def normalize_base_url(url: str) -> str:
    """去尾斜杠; 兼容网关常见写法原样保留(不擅自拼接 /v1)。"""
    return (url or "").rstrip("/")


def ai_configured() -> bool:
    return bool(ai_api_key() and ai_model())


def current_ai_provider() -> str:
    return _env("ASSISTANT_PROVIDER") or "openai_compat"


def current_ai_model() -> str:
    return ai_model()


def current_ai_context_window() -> int:
    """上下文窗口(tokens), 0 = 不做输入预算检查。"""
    raw = _env("ASSISTANT_CONTEXT_WINDOW") or "200000"
    try:
        return max(0, int(raw))
    except ValueError:
        return 200000


def current_ai_max_output_tokens() -> int:
    raw = _env("ASSISTANT_MAX_OUTPUT_TOKENS", "LLM_MAX_TOKENS") or "4096"
    try:
        return max(256, int(raw))
    except ValueError:
        return 4096


def current_ai_round_checkpoint() -> int:
    raw = _env("ASSISTANT_ROUND_CHECKPOINT") or "100"
    try:
        return max(0, int(raw))
    except ValueError:
        return 100


def current_reasoning_context_key() -> str:
    return f"{current_ai_provider()}:{current_ai_model()}"


def default_auto_approve() -> bool:
    """默认免确认直接执行(按用户部署选择); 设为 false 可恢复确认卡闸门。"""
    raw = (_env("ASSISTANT_AUTO_APPROVE") or "true").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def llm_timeout() -> float:
    raw = _env("ASSISTANT_TIMEOUT_SEC", "LLM_TIMEOUT_SEC") or "180"
    try:
        return max(30.0, float(raw))
    except ValueError:
        return 180.0
