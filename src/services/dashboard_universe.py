# -*- coding: utf-8 -*-
"""
===================================
市场看板 · A 股标的池
===================================

看板需要在「全市场」层面统计涨跌家数、涨跌分布、榜单个股与 MA 覆盖率，
因此需要一个稳定的 A 股代码全集。这里复用 DSA 已维护的 ``stocks.index.json``
（前端自动补全同源，含 3 万余条 A/港/美股），只筛出沪深北 A 股，并将代码
转成腾讯行情接口所需的 ``sh/sz/bj + 6 位`` 形式。

模块级缓存：索引文件一次读入后常驻内存；文件更新（mtime 变化）时自动重建。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from threading import RLock

logger = logging.getLogger(__name__)

_LOCK = RLock()
_CACHE: tuple[float, list[dict]] | None = None

# 需要剔除的非股票标的（指数/ETF/B 股等在 tick-stock-panel 口径里也不计入个股广度）
_ALLOWED_SUFFIX = {".SH", ".SZ", ".BJ"}


def _candidate_index_paths() -> tuple[Path, ...]:
    try:
        from src.data.stock_index_loader import get_stock_index_candidate_paths

        return get_stock_index_candidate_paths()
    except Exception:  # pragma: no cover - 兜底路径
        repo_root = Path(__file__).resolve().parents[2]
        return (
            repo_root / "static" / "stocks.index.json",
            repo_root / "apps" / "dsa-web" / "public" / "stocks.index.json",
        )


def _resolve_index_path() -> Path | None:
    for path in _candidate_index_paths():
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            continue
    return None


def _market_of(suffix: str) -> str:
    return suffix.lstrip(".").lower()


def _parse_index_payload(payload) -> list[dict]:
    """把 stocks.index.json 的行规整成看板标的。

    行格式：[symbol '000001.SZ', 展示代码, 名称, 拼音, 缩写, 别名, 市场, 类型, 是否可用, 每手]
    """
    rows: list[dict] = []
    if not isinstance(payload, list):
        return rows
    seen: set[str] = set()
    for row in payload:
        if not isinstance(row, (list, tuple)) or len(row) < 8:
            continue
        symbol = str(row[0] or "").strip().upper()
        code = str(row[1] or "").strip()
        name = str(row[2] or "").strip()
        kind = str(row[7] or "").strip().lower()
        if not symbol or not code:
            continue
        suffix = Path(symbol).suffix.upper()
        if suffix not in _ALLOWED_SUFFIX or kind != "stock":
            continue
        if not code.isdigit() or len(code) != 6:
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        rows.append({
            "symbol": symbol,
            "code": code,
            "name": name,
            "market": _market_of(suffix),
            "tx_symbol": _market_of(suffix) + code,
        })
    return rows


def load_universe() -> list[dict]:
    """返回 A 股标的列表（带模块级缓存）。"""
    global _CACHE
    path = _resolve_index_path()
    if path is None:
        logger.warning("[dashboard] stocks.index.json 未找到，看板标的池为空")
        return []

    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0

    with _LOCK:
        if _CACHE is not None and _CACHE[0] == mtime:
            return _CACHE[1]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            rows = _parse_index_payload(payload)
        except Exception as exc:  # noqa: BLE001 - 索引损坏不应拖垮看板
            logger.warning("[dashboard] 标的池读取失败 %s: %s", path, exc)
            return []
        _CACHE = (mtime, rows)
        logger.info("[dashboard] 标的池加载完成: %s 只 A 股 (来源 %s)", len(rows), path)
        return rows


def clear_cache() -> None:
    global _CACHE
    with _LOCK:
        _CACHE = None
