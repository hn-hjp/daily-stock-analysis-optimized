# -*- coding: utf-8 -*-
"""AI 助手会话历史服务端存储 — 移植自 TSP assistant/sessions.py。

单用户, 前端为主写入方, 后端只存取与裁剪; localStorage 降级为启动缓存。
文件: <DSA 根>/data/assistant_sessions.json
容量纪律: ≤20 会话 × 每会话 ≤200 条消息。写走临时文件 + os.replace 原子替换。
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_SESSIONS = 20
MAX_MESSAGES_PER_SESSION = 200
_FILENAME = "assistant_sessions.json"

_cache: dict[str, Any] | None = None
_cache_sig: tuple[int, int] | None = None


def _data_dir() -> Path:
    base = Path(__file__).resolve().parents[2]  # src/assistant -> src -> <app root>
    configured = (os.getenv("DSA_DATA_DIR") or "").strip()
    return Path(configured) if configured else base / "data"


def _path() -> Path:
    p = _data_dir() / _FILENAME
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _signature(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _sanitize_sessions(data: Any) -> list[dict]:
    if not isinstance(data, dict):
        return []
    sessions = data.get("sessions")
    if not isinstance(sessions, list):
        return []
    out: list[dict] = []
    for s in sessions:
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]:
            continue
        msgs = s.get("messages")
        if not isinstance(msgs, list):
            msgs = []
        out.append({**s, "messages": msgs[-MAX_MESSAGES_PER_SESSION:]})
    return out[:MAX_SESSIONS]


def _sanitize_active(data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("activeId"), str):
        return data["activeId"]
    return ""


def load_sessions() -> dict[str, Any]:
    global _cache, _cache_sig
    p = _path()
    sig = _signature(p)
    if sig is None:
        return {"sessions": [], "activeId": ""}
    if _cache is not None and sig == _cache_sig:
        return _cache
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 损坏文件视为无历史
        logger.warning("assistant sessions 文件损坏, 视为空: %s", exc)
        return {"sessions": [], "activeId": ""}
    result = {"sessions": _sanitize_sessions(data), "activeId": _sanitize_active(data)}
    _cache, _cache_sig = result, sig
    return result


def save_sessions(payload: dict[str, Any]) -> int:
    global _cache, _cache_sig
    doc = {"sessions": _sanitize_sessions(payload), "activeId": _sanitize_active(payload)}
    p = _path()
    text = json.dumps(doc, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(prefix=".assistant_sessions_", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _cache, _cache_sig = doc, _signature(p)
    return len(doc["sessions"])
