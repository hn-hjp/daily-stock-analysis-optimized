# -*- coding: utf-8 -*-
"""Configuration field metadata registry.

This module is the single source of truth for configuration UI metadata,
validation hints, and category grouping.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Optional

from src.core.config_schema import FIELDS_BY_CATEGORY
from src.config import (
    AGENT_CONTEXT_COMPRESSION_PROFILES,
    AGENT_MAX_STEPS_DEFAULT,
)
from src.notification_noise import NOTIFICATION_SEVERITIES
from src.notification_routing import ROUTABLE_NOTIFICATION_CHANNELS

SCHEMA_VERSION = "2026-06-29-claude-code-cli-backend"

_CATEGORY_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "category": "base",
        "title": "Base Settings",
        "description": "Watchlist and foundational application settings.",
        "display_order": 10,
    },
    {
        "category": "ai_model",
        "title": "AI Model",
        "description": "Model providers, model names, and inference parameters.",
        "display_order": 20,
    },
    {
        "category": "data_source",
        "title": "Data Source",
        "description": "Market data provider credentials and priority settings.",
        "display_order": 30,
    },
    {
        "category": "notification",
        "title": "Notification",
        "description": "Bot, webhook, and push channel related settings.",
        "display_order": 40,
    },
    {
        "category": "system",
        "title": "System",
        "description": "Runtime and scheduling controls.",
        "display_order": 50,
    },
    {
        "category": "agent",
        "title": "Agent",
        "description": "Agent mode and strategy-skill settings.",
        "display_order": 55,
    },
    {
        "category": "backtest",
        "title": "Backtest",
        "description": "Backtest engine behavior and evaluation parameters.",
        "display_order": 60,
    },
    {
        "category": "uncategorized",
        "title": "Uncategorized",
        "description": "Keys not mapped in the field registry.",
        "display_order": 99,
    },
]

WEB_SETTINGS_HIDDEN_FROM_UI = {
    # Optional FXMacroData authorization is read from the process environment
    # when a tool runs; it is not a Web settings or model-input field.
    "FXMACRODATA_API_KEY",
    "DATABASE_PATH",
    "SQLITE_WAL_ENABLED",
    "SQLITE_BUSY_TIMEOUT_MS",
    "SQLITE_WRITE_RETRY_MAX",
    "SQLITE_WRITE_RETRY_BASE_DELAY",
    "USE_PROXY",
    "PROXY_HOST",
    "PROXY_PORT",
    "SEARXNG_TIMEOUT_SECONDS",
    # CLI-only schedule-mode behavior (python main.py --schedule); the WebUI
    # runtime scheduler does not consult the startup dedup gate.
    "SCHEDULE_STARTUP_DEDUP",
}

_FIELD_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    key: value
    for fields in FIELDS_BY_CATEGORY.values()
    for key, value in fields.items()
}

_DOC_FULL_GUIDE_ENV = [
    {
        "label": "完整指南：环境变量完整列表",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#环境变量完整列表",
    },
]

_DOC_FULL_GUIDE_SEARCH = [
    {
        "label": "完整指南：搜索服务配置",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#搜索服务配置",
    },
]

_DOC_FULL_GUIDE_DATA_SOURCE = [
    {
        "label": "完整指南：数据源配置",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#数据源配置",
    },
]

_DOC_FULL_GUIDE_NOTIFICATION = [
    {
        "label": "完整指南：通知渠道配置",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#通知渠道详细配置",
    },
]

_DOC_LLM_CONFIG = [
    {
        "label": "LLM 配置指南",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/LLM_CONFIG_GUIDE.md",
    },
    {
        "label": "LLM 服务商配置速查",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/llm-providers.md",
    },
]

_DOC_CUSTOM_WEBHOOK = [
    {
        "label": "完整指南：自定义 Webhook",
        "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#自定义-webhook",
    },
]

_FIELD_HELP_METADATA: Dict[str, Dict[str, Any]] = {
    "ANSPIRE_LLM_ENABLED": {
        "help_key": "settings.ai_model.anspire_llm",
        "examples": [
            "ANSPIRE_LLM_ENABLED=true",
            "ANSPIRE_API_KEYS=your_anspire_key",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": [],
    },
    "ANSPIRE_LLM_BASE_URL": {
        "help_key": "settings.ai_model.anspire_llm",
        "examples": [
            "ANSPIRE_LLM_BASE_URL=https://open-gateway.anspire.cn/v6",
            "ANSPIRE_LLM_BASE_URL=https://open-gateway.anspire.ai/v6",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["base_url_must_match_provider"],
    },
    "ANSPIRE_LLM_MODEL": {
        "help_key": "settings.ai_model.anspire_llm",
        "examples": [
            "ANSPIRE_LLM_MODEL=Doubao-Seed-2.0-lite",
            "LITELLM_MODEL=openai/Doubao-Seed-2.0-lite",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": [],
    },
    "DEEPSEEK_API_KEYS": {
        "help_key": "settings.ai_model.provider_keys",
        "examples": [
            "DEEPSEEK_API_KEYS=sk-xxxx,sk-yyyy",
            "LITELLM_MODEL=deepseek/deepseek-v4-flash",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "GEMINI_API_KEYS": {
        "help_key": "settings.ai_model.provider_keys",
        "examples": [
            "GEMINI_API_KEYS=your_gemini_key_1,your_gemini_key_2",
            "LITELLM_MODEL=gemini/gemini-3.6-flash",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "GEMINI_MODEL": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "GEMINI_MODEL=gemini-3.6-flash",
            "LITELLM_MODEL=gemini/gemini-3.6-flash",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "GEMINI_MODEL_FALLBACK": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "GEMINI_MODEL_FALLBACK=gemini-3.5-flash-lite",
            "LITELLM_FALLBACK_MODELS=gemini/gemini-3.5-flash-lite",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "GEMINI_TEMPERATURE": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "GEMINI_TEMPERATURE=0.7",
            "LLM_TEMPERATURE=0.7",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "OPENAI_API_KEYS": {
        "help_key": "settings.ai_model.provider_keys",
        "examples": [
            "OPENAI_API_KEYS=sk-xxxx,sk-yyyy",
            "OPENAI_BASE_URL=https://api.example.com/v1",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "OPENAI_MODEL": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "OPENAI_MODEL=gpt-6.1-sol",
            "LITELLM_MODEL=openai/gpt-6.1-sol",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "OPENAI_VISION_MODEL": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "OPENAI_VISION_MODEL=gpt-6.1-sol",
            "VISION_MODEL=openai/gpt-6.1-sol",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "OPENAI_TEMPERATURE": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "OPENAI_TEMPERATURE=0.7",
            "LLM_TEMPERATURE=0.7",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "ANTHROPIC_API_KEYS": {
        "help_key": "settings.ai_model.provider_keys",
        "examples": [
            "ANTHROPIC_API_KEYS=sk-ant-xxxx,sk-ant-yyyy",
            "LITELLM_MODEL=anthropic/claude-sonnet-4-6",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "ANTHROPIC_MODEL": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "ANTHROPIC_MODEL=claude-sonnet-4-6",
            "LITELLM_MODEL=anthropic/claude-sonnet-4-6",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "ANTHROPIC_TEMPERATURE": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "ANTHROPIC_TEMPERATURE=0.7",
            "LLM_TEMPERATURE=0.7",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "ANTHROPIC_MAX_TOKENS": {
        "help_key": "settings.ai_model.legacy_provider_params",
        "examples": [
            "ANTHROPIC_MAX_TOKENS=8192",
        ],
        "docs": _DOC_LLM_CONFIG,
        "warning_codes": ["legacy_provider_setting"],
    },
    "TICKPLUS_API_KEY": {
        "help_key": "settings.data_source.TICKPLUS_API_KEY",
        "examples": [
            "TICKPLUS_API_KEY=your_tickplus_key",
        ],
        "docs": [{"label": "TickPlus (Recommended) — Register", "href": "http://www.tickplus.org/register?reg=5433cf922395"}, *_DOC_FULL_GUIDE_DATA_SOURCE],
        "warning_codes": ["secret_value"],
    },
    "TICKPLUS_PRIORITY": {
        "help_key": "settings.data_source.TICKPLUS_PRIORITY",
        "examples": ["TICKPLUS_PRIORITY=0"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "TICKFLOW_API_KEY": {
        "help_key": "settings.data_source.TICKFLOW_API_KEY",
        "examples": [
            "TICKFLOW_API_KEY=your_tickflow_key",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": ["secret_value"],
    },
    "TICKFLOW_PRIORITY": {
        "help_key": "settings.data_source.TICKFLOW_PRIORITY",
        "examples": ["TICKFLOW_PRIORITY=2"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "MX_APIKEY": {
        "help_key": "settings.data_source.MX_APIKEY",
        "examples": [
            "MX_APIKEY=mkt_your_miaoxiang_key",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": ["secret_value"],
    },
    "MX_PRIORITY": {
        "help_key": "settings.data_source.MX_PRIORITY",
        "examples": ["MX_PRIORITY=6"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "MX_MCP_API_KEY": {
        "help_key": "settings.data_source.MX_MCP_API_KEY",
        "examples": ["MX_MCP_API_KEY=em_your_miaoxiang_mcp_key"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": ["secret_value"],
    },
    "MX_MCP_ENABLED": {
        "help_key": "settings.data_source.MX_MCP_ENABLED",
        "examples": ["MX_MCP_ENABLED=true"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "MX_MCP_URL": {
        "help_key": "settings.data_source.MX_MCP_URL",
        "examples": ["MX_MCP_URL=https://mxapi.eastmoney.com/mxds/mcp"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "MX_MCP_TIMEOUT_SECONDS": {
        "help_key": "settings.data_source.MX_MCP_TIMEOUT_SECONDS",
        "examples": ["MX_MCP_TIMEOUT_SECONDS=60"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "MX_MCP_CACHE_TTL_SECONDS": {
        "help_key": "settings.data_source.MX_MCP_CACHE_TTL_SECONDS",
        "examples": ["MX_MCP_CACHE_TTL_SECONDS=300"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "TICKFLOW_KLINE_ADJUST": {
        "help_key": "settings.data_source.TICKFLOW_KLINE_ADJUST",
        "examples": ["TICKFLOW_KLINE_ADJUST=none"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "TICKFLOW_BATCH_DAILY_ENABLED": {
        "help_key": "settings.data_source.TICKFLOW_BATCH_DAILY_ENABLED",
        "examples": ["TICKFLOW_BATCH_DAILY_ENABLED=true"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "TICKFLOW_BATCH_SIZE": {
        "help_key": "settings.data_source.TICKFLOW_BATCH_SIZE",
        "examples": ["TICKFLOW_BATCH_SIZE=100"],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
    },
    "SERPAPI_API_KEYS": {
        "help_key": "settings.data_source.search_api_keys",
        "examples": [
            "SERPAPI_API_KEYS=serpapi_key_1,serpapi_key_2",
        ],
        "docs": _DOC_FULL_GUIDE_SEARCH,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "BRAVE_API_KEYS": {
        "help_key": "settings.data_source.search_api_keys",
        "examples": [
            "BRAVE_API_KEYS=brave_key_1,brave_key_2",
        ],
        "docs": _DOC_FULL_GUIDE_SEARCH,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "BOCHA_API_KEYS": {
        "help_key": "settings.data_source.search_api_keys",
        "examples": [
            "BOCHA_API_KEYS=bocha_key_1,bocha_key_2",
        ],
        "docs": _DOC_FULL_GUIDE_SEARCH,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "MINIMAX_API_KEYS": {
        "help_key": "settings.data_source.search_api_keys",
        "examples": [
            "MINIMAX_API_KEYS=minimax_key_1,minimax_key_2",
        ],
        "docs": _DOC_FULL_GUIDE_SEARCH,
        "warning_codes": ["secret_value", "comma_separated_keys"],
    },
    "SEARXNG_PUBLIC_INSTANCES_ENABLED": {
        "help_key": "settings.data_source.SEARXNG_BASE_URLS",
        "examples": [
            "SEARXNG_PUBLIC_INSTANCES_ENABLED=false",
            "SEARXNG_PUBLIC_INSTANCES_ENABLED=true",
        ],
        "docs": _DOC_FULL_GUIDE_SEARCH,
        "warning_codes": ["public_instance_stability"],
    },
    "BIAS_THRESHOLD": {
        "help_key": "settings.data_source.BIAS_THRESHOLD",
        "examples": [
            "BIAS_THRESHOLD=5.0",
            "BIAS_THRESHOLD=8.0",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": [],
    },
    "PYTDX_HOST": {
        "help_key": "settings.data_source.pytdx",
        "examples": [
            "PYTDX_HOST=119.147.212.81",
            "PYTDX_PORT=7709",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": [],
    },
    "PYTDX_PORT": {
        "help_key": "settings.data_source.pytdx",
        "examples": [
            "PYTDX_PORT=7709",
            "PYTDX_HOST=119.147.212.81",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": [],
    },
    "PYTDX_SERVERS": {
        "help_key": "settings.data_source.pytdx",
        "examples": [
            "PYTDX_SERVERS=119.147.212.81:7709,119.147.212.81:7711",
        ],
        "docs": _DOC_FULL_GUIDE_DATA_SOURCE,
        "warning_codes": ["overrides_pytdx_host_port"],
    },
    "DINGTALK_APP_KEY": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "DINGTALK_APP_KEY=your_dingtalk_app_key",
            "DINGTALK_APP_SECRET=your_dingtalk_app_secret",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "DINGTALK_APP_SECRET": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "DINGTALK_APP_SECRET=your_dingtalk_app_secret",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "PUSHPLUS_TOKEN": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "PUSHPLUS_TOKEN=your_pushplus_token",
            "PUSHPLUS_TOPIC=your_pushplus_topic",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "CUSTOM_WEBHOOK_BEARER_TOKEN": {
        "help_key": "settings.notification.CUSTOM_WEBHOOK_URLS",
        "examples": [
            "CUSTOM_WEBHOOK_BEARER_TOKEN=your_bearer_token",
        ],
        "docs": _DOC_CUSTOM_WEBHOOK,
        "warning_codes": ["secret_value"],
    },
    "CUSTOM_WEBHOOK_BODY_TEMPLATE": {
        "help_key": "settings.notification.CUSTOM_WEBHOOK_URLS",
        "examples": [
            'CUSTOM_WEBHOOK_BODY_TEMPLATE={"msg_type":"text","content":$content_json}',
            'CUSTOM_WEBHOOK_BODY_TEMPLATE={"title":$title_json,"text":$content_json}',
        ],
        "docs": _DOC_CUSTOM_WEBHOOK,
        "warning_codes": ["json_template_must_render_object"],
    },
    "FEISHU_WEBHOOK_SECRET": {
        "help_key": "settings.notification.FEISHU_WEBHOOK_URL",
        "examples": [
            "FEISHU_WEBHOOK_SECRET=your_feishu_webhook_secret",
        ],
        "docs": [
            *_DOC_FULL_GUIDE_NOTIFICATION,
            {
                "label": "飞书机器人配置专题",
                "href": "https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/bot/feishu-bot-config.md",
            },
        ],
        "warning_codes": ["secret_value"],
    },
    "FEISHU_WEBHOOK_KEYWORD": {
        "help_key": "settings.notification.FEISHU_WEBHOOK_URL",
        "examples": [
            "FEISHU_WEBHOOK_KEYWORD=股票日报",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "FEISHU_APP_ID": {
        "help_key": "settings.notification.FEISHU_WEBHOOK_URL",
        "examples": [
            "FEISHU_APP_ID=cli_xxxxx",
            "FEISHU_APP_SECRET=your_feishu_app_secret",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["not_webhook_delivery"],
    },
    "FEISHU_APP_SECRET": {
        "help_key": "settings.notification.FEISHU_WEBHOOK_URL",
        "examples": [
            "FEISHU_APP_SECRET=your_feishu_app_secret",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value", "not_webhook_delivery"],
    },
    "TELEGRAM_MESSAGE_THREAD_ID": {
        "help_key": "settings.notification.telegram",
        "examples": [
            "TELEGRAM_MESSAGE_THREAD_ID=123",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "DISCORD_MAIN_CHANNEL_ID": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "DISCORD_MAIN_CHANNEL_ID=123456789012345678",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "DISCORD_INTERACTIONS_PUBLIC_KEY": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "DISCORD_INTERACTIONS_PUBLIC_KEY=your_discord_public_key",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "SLACK_CHANNEL_ID": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "SLACK_CHANNEL_ID=C0123456789",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "SLACK_WEBHOOK_URL": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "SLACK_WEBHOOK_URL=https://hooks.slack.com/services/xxx/yyy/zzz",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["webhook_secret_value"],
    },
    "PUSHOVER_USER_KEY": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "PUSHOVER_USER_KEY=your_pushover_user_key",
            "PUSHOVER_API_TOKEN=your_pushover_api_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "PUSHOVER_API_TOKEN": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "PUSHOVER_API_TOKEN=your_pushover_api_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "NTFY_URL": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "NTFY_URL=https://ntfy.sh/your_topic",
            "NTFY_TOKEN=your_ntfy_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["webhook_secret_value"],
    },
    "NTFY_TOKEN": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "NTFY_TOKEN=your_ntfy_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "GOTIFY_URL": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "GOTIFY_URL=https://gotify.example.com",
            "GOTIFY_TOKEN=your_gotify_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["webhook_secret_value"],
    },
    "GOTIFY_TOKEN": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "GOTIFY_TOKEN=your_gotify_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "PUSHPLUS_TOPIC": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "PUSHPLUS_TOPIC=your_pushplus_topic",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": [],
    },
    "SERVERCHAN3_SENDKEY": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "SERVERCHAN3_SENDKEY=your_serverchan3_sendkey",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
    "ASTRBOT_URL": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "ASTRBOT_URL=https://astrbot.example.com/webhook",
            "ASTRBOT_TOKEN=your_astrbot_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["webhook_secret_value"],
    },
    "ASTRBOT_TOKEN": {
        "help_key": "settings.notification.chat_bots",
        "examples": [
            "ASTRBOT_TOKEN=your_astrbot_token",
        ],
        "docs": _DOC_FULL_GUIDE_NOTIFICATION,
        "warning_codes": ["secret_value"],
    },
}


def get_category_definitions() -> List[Dict[str, Any]]:
    """Return deep-copied category metadata."""
    return deepcopy(_CATEGORY_DEFINITIONS)


def get_registered_field_keys() -> List[str]:
    """Return all explicitly registered keys."""
    return list(_FIELD_DEFINITIONS.keys())


def _extract_option_values(options: List[Any]) -> List[str]:
    """Extract canonical option values from string/object style select options."""
    values: List[str] = []
    for option in options:
        if isinstance(option, str):
            values.append(option)
            continue
        if isinstance(option, dict):
            value = option.get("value")
            if isinstance(value, str) and value:
                values.append(value)
    return values


def get_field_definition(key: str, value_hint: Optional[str] = None) -> Dict[str, Any]:
    """Return field definition for key, including inferred fallback metadata."""
    key_upper = key.upper()
    if key_upper in _FIELD_DEFINITIONS:
        field = deepcopy(_FIELD_DEFINITIONS[key_upper])
        if key_upper in _FIELD_HELP_METADATA:
            field.update(deepcopy(_FIELD_HELP_METADATA[key_upper]))
        field["key"] = key_upper
        validation = deepcopy(field.get("validation") or {})
        option_values = _extract_option_values(field.get("options", []))
        if field.get("ui_control") == "select" and option_values and "enum" not in validation:
            validation["enum"] = option_values
        field["validation"] = validation
        return field

    category = _infer_category(key_upper)
    data_type = _infer_data_type(key_upper, value_hint)
    field = {
        "key": key_upper,
        "title": key_upper.replace("_", " ").title(),
        "description": "Auto-inferred field metadata.",
        "category": category,
        "data_type": data_type,
        "ui_control": _infer_ui_control(data_type, key_upper),
        "is_sensitive": _is_sensitive_key(key_upper),
        "is_required": False,
        "is_editable": True,
        "default_value": None,
        "options": [],
        "validation": {},
        "display_order": 9000,
    }
    return field


def build_schema_response() -> Dict[str, Any]:
    """Build schema payload grouped by category."""
    category_map: Dict[str, Dict[str, Any]] = {}
    for category in get_category_definitions():
        category_map[category["category"]] = {**category, "fields": []}

    for key in sorted(_FIELD_DEFINITIONS.keys()):
        field = get_field_definition(key)
        category_map[field["category"]]["fields"].append(field)

    categories = sorted(category_map.values(), key=lambda item: item["display_order"])
    for category in categories:
        category["fields"] = sorted(
            category["fields"],
            key=lambda item: (item.get("display_order", 9999), item["key"]),
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "categories": categories,
    }


def _is_sensitive_key(key: str) -> bool:
    markers = ("KEY", "TOKEN", "SECRET", "PASSWORD")
    return any(marker in key for marker in markers)


def _infer_category(key: str) -> str:
    if key == "STOCK_LIST":
        return "base"
    if key.startswith("BACKTEST_"):
        return "backtest"
    if key.startswith(("GEMINI_", "OPENAI_", "ANTHROPIC_", "LITELLM_", "AIHUBMIX_", "DEEPSEEK_", "LLM_")):
        return "ai_model"
    if key.endswith("_PRIORITY") or key.startswith(
        (
            "TUSHARE",
            "TICKPLUS",
            "TICKFLOW",
            "AKSHARE",
            "EFINANCE",
            "PYTDX",
            "BAOSTOCK",
            "YFINANCE",
            "TAVILY",
            "SERPAPI",
            "BRAVE",
            "BOCHA",
            "ANSPIRE",
            "SEARXNG",
            "NEWS_",
            "BIAS_",
        )
    ) or key in ("ENABLE_REALTIME_QUOTE", "ENABLE_CHIP_DISTRIBUTION"):
        return "data_source"
    if key.startswith((
        "WECHAT",
        "FEISHU",
        "TELEGRAM",
        "EMAIL",
        "PUSHOVER",
        "NTFY",
        "GOTIFY",
        "PUSHPLUS",
        "SERVERCHAN",
        "DINGTALK",
        "DISCORD",
        "SLACK",
        "CUSTOM_WEBHOOK",
        "WECOM",
        "ASTRBOT",
    )) or "WEBHOOK" in key:
        return "notification"
    if key.startswith(("LOG_", "SCHEDULE_", "WEBUI_", "HTTP_", "HTTPS_", "MAX_", "DEBUG", "MARKET_REVIEW_", "TRADING_DAY_", "ANALYSIS_DELAY")):
        return "system"
    return "uncategorized"


def _infer_data_type(key: str, value_hint: Optional[str]) -> str:
    if key.endswith("_TIME"):
        return "time"
    if value_hint is None:
        return "string"

    lowered = value_hint.strip().lower()
    if lowered in {"true", "false"}:
        return "boolean"

    try:
        int(value_hint)
        return "integer"
    except (TypeError, ValueError):
        pass

    try:
        float(value_hint)
        return "number"
    except (TypeError, ValueError):
        pass

    if key in {"STOCK_LIST", "EMAIL_RECEIVERS", "CUSTOM_WEBHOOK_URLS"}:
        return "array"
    return "string"


def _infer_ui_control(data_type: str, key: str) -> str:
    if _is_sensitive_key(key):
        return "password"
    if data_type == "boolean":
        return "switch"
    if data_type in {"integer", "number"}:
        return "number"
    if data_type == "time":
        return "time"
    if data_type == "array":
        return "textarea"
    return "text"
