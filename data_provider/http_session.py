# -*- coding: utf-8 -*-
"""进程内共享 HTTP 连接池。

背景：各 fetcher 过去直接调用 ``requests.get/post``，每次抓取都要新建
TCP 连接并重新做 TLS 握手。一轮 15 只股票的行情/日线/新闻抓取会产生
上百次握手，在 RTT 20~40ms 的链路上累计浪费数秒到十几秒。

这里提供一个进程级唯一的 ``requests.Session``：连接池复用、默认 UA、
统一的 5xx 重试策略。各 fetcher 只需把 ``requests.get(...)`` 换成
``get_shared_session().get(...)``，语义（headers/timeout/verify）保持不变。

注意：
* 不要在这里设置 ``verify=False``；证书校验必须保留。
* 重试只覆盖"连接层可重试"的情况（502/503/504 与连接重置），不覆盖
  4xx——业务错误（如 403 配额不足）应当立刻失败交给上层降级。
"""

from __future__ import annotations

import logging
import os
from typing import Optional

import requests
from requests.adapters import HTTPAdapter

try:  # urllib3 v2
    from urllib3.util.retry import Retry
except ImportError:  # pragma: no cover - urllib3 v1 fallback
    from requests.packages.urllib3.util.retry import Retry  # type: ignore

logger = logging.getLogger(__name__)

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# 每主机连接池上限。与 MAX_WORKERS=2 的抓取并发相匹配，留出倍数余量，
# 既避免每条请求新建连接，也不放大对上游的并发压力（东财断连治理的前提）。
_POOL_CONNECTIONS = int(os.getenv("HTTP_POOL_CONNECTIONS", "10") or 10)
_POOL_MAXSIZE = int(os.getenv("HTTP_POOL_MAXSIZE", "20") or 20)

_session: Optional[requests.Session] = None


def get_shared_session() -> requests.Session:
    """返回进程级共享 Session（惰性创建，线程内复用连接池）。"""
    global _session
    if _session is not None:
        return _session

    session = requests.Session()
    retry = Retry(
        total=1,
        connect=1,
        read=0,
        status=1,
        backoff_factor=0.3,
        status_forcelist=(500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        pool_connections=_POOL_CONNECTIONS,
        pool_maxsize=_POOL_MAXSIZE,
        max_retries=retry,
        pool_block=False,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": _DEFAULT_UA})
    logger.debug(
        "Shared HTTP session created (pool_connections=%d, pool_maxsize=%d)",
        _POOL_CONNECTIONS,
        _POOL_MAXSIZE,
    )
    _session = session
    return _session


def reset_shared_session() -> None:
    """关闭并丢弃共享 Session（测试或显式重置时使用）。"""
    global _session
    if _session is not None:
        try:
            _session.close()
        except Exception:  # pragma: no cover - 关闭失败不影响后续重建
            pass
        _session = None


class _RequestsCompat:
    """``requests`` 模块的兼容视图：请求方法走共享 Session，其余属性转发原模块。

    这样 ``requests.get(...)`` 的调用点写法不变，既复用了连接池，也保留了
    测试用 ``monkeypatch.setattr(fetcher.requests, "get", ...)`` 的桩能力
    （桩是实例属性，优先级高于 __getattr__ 转发）。
    """

    def __getattr__(self, name):
        if name in ("get", "post", "put", "patch", "delete", "head", "request"):
            return getattr(get_shared_session(), name)
        return getattr(requests, name)


requests_compat = _RequestsCompat()
