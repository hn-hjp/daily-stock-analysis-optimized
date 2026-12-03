# -*- coding: utf-8 -*-
"""Minimal Streamable-HTTP MCP client for the Eastmoney Miaoxiang server.

The DSA agent executes tool handlers synchronously, while the MCP SDK is
asynchronous.  Each call therefore runs in an isolated worker thread with its
own event loop, which keeps the integration safe whether the caller already has
a loop running or not.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_MX_MCP_URL = "https://mxapi.eastmoney.com/mxds/mcp"
DEFAULT_MX_MCP_TIMEOUT_SECONDS = 60.0
DEFAULT_MX_MCP_CACHE_TTL_SECONDS = 300.0

# Read-only MCP tools are safe to cache briefly.  TTL is intentionally
# conservative: news stays fresh, while macro/announcement data can be reused
# longer.  The per-tool value is multiplied by MX_MCP_CACHE_TTL_SECONDS.
_TOOL_TTL_MULTIPLIERS = {
    "mx_finance_search_news": 1.0,
    "mx_finance_search_notice": 2.0,
    "mx_macro_data": 6.0,
    "mx_ashare_finance_data": 0.33,
    "mx_hk_finance_data": 0.33,
    "mx_us_finance_data": 0.33,
    "mx_fund_finance_data": 0.33,
    "mx_bond_finance_data": 0.33,
    "mx_index_block_finance_data": 0.33,
    "mx_comprehensive_finance_data": 0.33,
    "mx_stocks_screener": 1.0,
    "mx_stock_kline_chart": 0.1,
}


class _MxToolCache:
    """Small LRU TTL cache with per-key single-flight execution."""

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
        self._locks: Dict[str, threading.Lock] = {}
        self._lock = threading.RLock()

    def get_or_load(
        self,
        key: str,
        ttl_seconds: float,
        loader,
    ) -> Dict[str, Any]:
        if ttl_seconds <= 0:
            return loader()

        with self._lock:
            self._prune_expired_locked()
            entry = self._entries.get(key)
            if entry is not None and entry[0] > time.monotonic():
                self._entries.move_to_end(key)
                return copy.deepcopy(entry[1])
            key_lock = self._locks.get(key)
            if key_lock is None:
                key_lock = threading.Lock()
                self._locks[key] = key_lock

        # Same-query callers queue here; the first successful result is then
        # read from the cache by the rest instead of hitting the MCP server.
        with key_lock:
            with self._lock:
                entry = self._entries.get(key)
                if entry is not None and entry[0] > time.monotonic():
                    self._entries.move_to_end(key)
                    return copy.deepcopy(entry[1])

            result = loader()
            if isinstance(result, dict) and result.get("ok"):
                with self._lock:
                    self._entries[key] = (time.monotonic() + ttl_seconds, copy.deepcopy(result))
                    self._entries.move_to_end(key)
                    while len(self._entries) > self._max_entries:
                        self._entries.popitem(last=False)
            return result

    def _prune_expired_locked(self) -> None:
        now = time.monotonic()
        stale = [key for key, (expires_at, _) in self._entries.items() if expires_at <= now]
        for key in stale:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._locks.clear()



@dataclass(frozen=True)
class MxMcpSettings:
    api_key: str
    url: str = DEFAULT_MX_MCP_URL
    enabled: bool = True
    timeout_seconds: float = DEFAULT_MX_MCP_TIMEOUT_SECONDS
    cache_ttl_seconds: float = DEFAULT_MX_MCP_CACHE_TTL_SECONDS

    @property
    def available(self) -> bool:
        return bool(self.enabled and self.api_key and self.url)


def resolve_mx_mcp_settings(config: Any = None) -> MxMcpSettings:
    """Read MCP settings from DSA config without exposing the credential."""
    if config is None:
        from src.config import get_config

        config = get_config()

    raw_key = getattr(config, "em_api_key", "")
    key = raw_key.strip() if isinstance(raw_key, str) else ""
    raw_url = getattr(config, "mx_mcp_url", DEFAULT_MX_MCP_URL)
    url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip() else DEFAULT_MX_MCP_URL
    raw_timeout = getattr(config, "mx_mcp_timeout_seconds", DEFAULT_MX_MCP_TIMEOUT_SECONDS)
    try:
        timeout = float(raw_timeout)
    except (TypeError, ValueError):
        timeout = DEFAULT_MX_MCP_TIMEOUT_SECONDS
    if timeout < 5.0:
        timeout = DEFAULT_MX_MCP_TIMEOUT_SECONDS

    raw_cache_ttl = getattr(config, "mx_mcp_cache_ttl_seconds", DEFAULT_MX_MCP_CACHE_TTL_SECONDS)
    try:
        cache_ttl = float(raw_cache_ttl)
    except (TypeError, ValueError):
        cache_ttl = DEFAULT_MX_MCP_CACHE_TTL_SECONDS
    cache_ttl = max(0.0, min(cache_ttl, 3600.0))

    return MxMcpSettings(
        api_key=key,
        url=url,
        enabled=bool(getattr(config, "mx_mcp_enabled", True)),
        timeout_seconds=timeout,
        cache_ttl_seconds=cache_ttl,
    )


def _text_from_block(block: Any) -> Optional[str]:
    text = getattr(block, "text", None)
    if text is None and isinstance(block, dict):
        text = block.get("text")
    return text if isinstance(text, str) else None


def _image_from_block(block: Any, image_dir: Path) -> Optional[Dict[str, Any]]:
    block_type = getattr(block, "type", None)
    if block_type is None and isinstance(block, dict):
        block_type = block.get("type")
    if block_type != "image":
        return None

    data = getattr(block, "data", None)
    mime_type = getattr(block, "mimeType", None)
    if isinstance(block, dict):
        data = data or block.get("data")
        mime_type = mime_type or block.get("mimeType")

    if not isinstance(data, str) or not data.strip():
        return {"type": "image", "error": "empty_image_payload"}

    suffix = "png"
    if isinstance(mime_type, str) and "/" in mime_type:
        candidate = mime_type.split("/", 1)[1].split("+", 1)[0].strip().lower()
        if candidate in {"png", "jpeg", "jpg", "gif", "webp"}:
            suffix = "jpg" if candidate == "jpeg" else candidate

    image_dir.mkdir(parents=True, exist_ok=True)
    filename = f"mx_mcp_{int(time.time())}_{uuid.uuid4().hex[:8]}.{suffix}"
    path = image_dir / filename
    try:
        path.write_bytes(base64.b64decode(data))
    except Exception as exc:
        logger.warning("[MX MCP] failed to persist image content: %s", type(exc).__name__)
        return {"type": "image", "error": "invalid_image_payload"}

    return {
        "type": "image",
        "path": str(path.resolve()),
        "mime_type": mime_type or f"image/{suffix}",
    }


class MxMcpClient:
    """Call tools exposed by ``mx-ds-mcp`` over Streamable HTTP."""

    def __init__(self, settings: MxMcpSettings) -> None:
        self.settings = settings
        self._image_dir = Path(
            os.getenv("MX_MCP_IMAGE_DIR")
            or (Path(__file__).resolve().parents[2] / "data" / "mx_mcp_images")
        )
        self._cache = _MxToolCache(max_entries=256)

    def _ttl_for_tool(self, tool_name: str) -> float:
        base = max(0.0, float(self.settings.cache_ttl_seconds))
        if base <= 0:
            return 0.0
        return base * _TOOL_TTL_MULTIPLIERS.get(tool_name, 0.5)

    @staticmethod
    def _cache_key(tool_name: str, arguments: Dict[str, Any]) -> str:
        canonical = json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
        return f"{tool_name}:{digest}"

    def call_tool(self, name: str, arguments: Dict[str, Any] | None = None) -> Dict[str, Any]:
        tool_name = str(name or "").strip()
        if not tool_name:
            return {"ok": False, "error": "invalid_tool", "message": "MCP tool name is empty"}
        if not self.settings.available:
            return {
                "ok": False,
                "error": "mx_mcp_unavailable",
                "message": "Miaoxiang MCP is disabled or EM_API_KEY/MX_MCP_API_KEY is not configured",
            }

        args = dict(arguments or {})
        ttl = self._ttl_for_tool(tool_name)
        cache_key = self._cache_key(tool_name, args)
        if ttl <= 0:
            return self._call_tool_uncached(tool_name, args)
        return self._cache.get_or_load(
            cache_key,
            ttl,
            lambda: self._call_tool_uncached(tool_name, args),
        )

    def _call_tool_uncached(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        timeout = self.settings.timeout_seconds
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mx-mcp") as pool:
                future = pool.submit(self._run_call, tool_name, args, timeout)
                return future.result(timeout=timeout + 15.0)
        except TimeoutError:
            logger.warning("[MX MCP] tool call timed out: %s", tool_name)
            return {
                "ok": False,
                "error": "mx_mcp_timeout",
                "message": f"Miaoxiang MCP tool call timed out after {timeout:g}s",
                "tool": tool_name,
            }
        except Exception as exc:
            logger.warning("[MX MCP] tool call failed: %s (%s)", tool_name, type(exc).__name__)
            return {
                "ok": False,
                "error": "mx_mcp_call_failed",
                "message": f"Miaoxiang MCP call failed: {type(exc).__name__}",
                "tool": tool_name,
            }

    def _run_call(self, tool_name: str, arguments: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        try:
            return asyncio.run(self._call_async(tool_name, arguments, timeout))
        except Exception as exc:
            logger.warning("[MX MCP] async call failed: %s (%s)", tool_name, type(exc).__name__)
            return {
                "ok": False,
                "error": "mx_mcp_connection_failed",
                "message": f"Miaoxiang MCP connection failed: {type(exc).__name__}",
                "tool": tool_name,
            }

    async def _call_async(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout: float,
    ) -> Dict[str, Any]:
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client
        except ImportError:
            return {
                "ok": False,
                "error": "mcp_dependency_missing",
                "message": "Python package 'mcp' is required for Miaoxiang MCP integration",
            }

        headers = {
            "em_api_key": self.settings.api_key,
            "Accept": "application/json, text/event-stream",
        }
        async with streamablehttp_client(
            self.settings.url,
            headers=headers,
            timeout=timeout,
            sse_read_timeout=max(timeout, 30.0),
        ) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments)

        texts: list[str] = []
        images: list[Dict[str, Any]] = []
        for block in getattr(result, "content", []) or []:
            text = _text_from_block(block)
            if text is not None:
                texts.append(text)
                continue
            image = _image_from_block(block, self._image_dir)
            if image is not None:
                images.append(image)

        is_error = bool(getattr(result, "isError", False))
        combined = "\n".join(texts).strip()
        parsed: Any = None
        if combined:
            try:
                parsed = json.loads(combined)
            except (TypeError, ValueError):
                parsed = combined

        if is_error:
            return {
                "ok": False,
                "error": "mx_mcp_tool_error",
                "message": parsed if isinstance(parsed, str) else "Miaoxiang MCP tool returned an error",
                "tool": tool_name,
                "content": parsed,
                "images": images,
            }

        payload: Dict[str, Any] = {"ok": True, "tool": tool_name}
        if parsed is not None:
            payload["data"] = parsed
        if images:
            payload["images"] = images
        if not texts and not images:
            payload["data"] = None
        return payload


_CLIENT: Optional[MxMcpClient] = None
_CLIENT_SIGNATURE: Optional[tuple] = None


def get_mx_mcp_client(config: Any = None) -> MxMcpClient:
    """Return a cached client bound to the current MCP settings."""
    global _CLIENT, _CLIENT_SIGNATURE

    settings = resolve_mx_mcp_settings(config)
    signature = (
        settings.api_key,
        settings.url,
        settings.timeout_seconds,
        settings.cache_ttl_seconds,
        settings.enabled,
    )
    if _CLIENT is None or _CLIENT_SIGNATURE != signature:
        _CLIENT = MxMcpClient(settings)
        _CLIENT_SIGNATURE = signature
    return _CLIENT


def reset_mx_mcp_client() -> None:
    global _CLIENT, _CLIENT_SIGNATURE
    _CLIENT = None
    _CLIENT_SIGNATURE = None
