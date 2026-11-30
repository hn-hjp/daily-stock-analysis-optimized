# -*- coding: utf-8 -*-
"""
===================================
市场看板 · 本地日线档案（历史指标支撑）
===================================

看板的「趋势强度」卡片需要全市场 MA5/MA20/MA60 站上比例与 60 日新高/新低，
这类指标必须有历史日线才能算。DSA 自带的 ``stock_daily`` 只覆盖被分析标的，
且不同数据源的复权口径不一，因此看板单独维护一份**只读用途**的轻量档案：

  - 独立 SQLite 文件 ``<data_dir>/dashboard_history.db``，不动 DSA 主库；
  - 表 ``bars(symbol, date, close, high, low, volume)``；
  - 预热任务：多线程拉取新浪日线（每股 70 根），写入档案，带进度与幂等；
  - 指标计算：按档案里最近 60 个交易日计算 MA 与新高/新低。

设计原则同 tick-stock-panel 的「首次获取行情 → 看板解锁」流程：档案未就绪时
看板照常展示实时部分，趋势卡片显示「历史数据积累中」，预热完成后自动可用。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Iterable

import requests

from src.config import get_config
from src.services.dashboard_universe import load_universe

logger = logging.getLogger(__name__)

DB_FILENAME = "dashboard_history.db"
_KLINE_URL = (
    "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "CN_MarketData.getKLineData?symbol={code}&scale=240&ma=no&datalen={n}"
)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://finance.sina.com.cn/",
}
_BARS_NEEDED = 70          # 多取几根，避免节假日缺口导致 MA60 不足
_HISTORY_DAYS = 60         # 看板口径：60 个交易日
_WORKERS = 12
_SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT NOT NULL,
    date   TEXT NOT NULL,
    close  REAL,
    high   REAL,
    low    REAL,
    volume REAL,
    PRIMARY KEY (symbol, date)
);
CREATE INDEX IF NOT EXISTS ix_bars_date ON bars(date);
"""

_state_lock = threading.Lock()
_state: dict = {
    "running": False,
    "total": 0,
    "done": 0,
    "failed": 0,
    "started_at": None,
    "finished_at": None,
    "error": None,
    "trigger": None,
}

_trend_cache: dict | None = None
_trend_cache_ts: float = 0.0
_TREND_TTL = 120.0
_trend_lock = threading.Lock()


# ---------------------------------------------------------------- 存储

def db_path() -> Path:
    data_dir = Path(get_config().database_path).expanduser().parent
    try:
        data_dir = data_dir.resolve()
    except OSError:
        pass
    return data_dir / DB_FILENAME


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_store() -> None:
    with _connect() as conn:
        conn.executescript(_SCHEMA)


def coverage() -> dict:
    """档案覆盖度：交易日数、已具备完整窗口的标的数。"""
    init_store()
    with _connect() as conn:
        days = conn.execute("SELECT COUNT(DISTINCT date) AS n FROM bars").fetchone()["n"]
        bars = conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"]
        ready = conn.execute(
            "SELECT COUNT(*) AS n FROM (SELECT symbol FROM bars GROUP BY symbol HAVING COUNT(*) >= ?)",
            (_HISTORY_DAYS,),
        ).fetchone()["n"]
        symbols = conn.execute("SELECT COUNT(DISTINCT symbol) AS n FROM bars").fetchone()["n"]
    total = len(load_universe())
    return {
        "days": int(days),
        "bars": int(bars),
        "symbols": int(symbols),
        "ready_symbols": int(ready),
        "total_symbols": int(total),
        "needed_days": _HISTORY_DAYS,
        "ready": bool(days >= _HISTORY_DAYS and ready >= max(1, int(total * 0.9))),
    }


# ---------------------------------------------------------------- 拉取

def _fetch_symbol_bars(symbol: str, tx_symbol: str) -> list[tuple]:
    try:
        resp = requests.get(
            _KLINE_URL.format(code=tx_symbol, n=_BARS_NEEDED), timeout=12, headers=_HEADERS
        )
        resp.raise_for_status()
        rows = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(str(exc)) from exc
    if not isinstance(rows, list):
        raise RuntimeError("empty payload")
    out: list[tuple] = []
    for row in rows:
        try:
            day = str(row.get("day") or "")[:10]
            if len(day) != 10:
                continue
            close = float(row.get("close"))
            high = float(row.get("high"))
            low = float(row.get("low"))
            volume = float(row.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        out.append((symbol, day, close, high, low, volume))
    return out


def _write_bars(rows: Iterable[tuple]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with _connect() as conn:
        conn.executemany(
            "INSERT INTO bars(symbol, date, close, high, low, volume) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(symbol, date) DO UPDATE SET close=excluded.close, high=excluded.high, "
            "low=excluded.low, volume=excluded.volume",
            rows,
        )
    return len(rows)


def _run_warmup(symbols: list[dict], trigger: str) -> None:
    global _trend_cache, _trend_cache_ts
    with _state_lock:
        _state.update({
            "running": True, "total": len(symbols), "done": 0, "failed": 0,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None, "error": None, "trigger": trigger,
        })
    try:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            future_map = {
                pool.submit(_fetch_symbol_bars, item["symbol"], item["tx_symbol"]): item
                for item in symbols
            }
            for future in as_completed(future_map):
                try:
                    written = _write_bars(future.result())
                    if written == 0:
                        raise RuntimeError("no bars")
                    with _state_lock:
                        _state["done"] += 1
                except Exception as exc:  # noqa: BLE001
                    with _state_lock:
                        _state["failed"] += 1
                    logger.debug("[dashboard] 日线拉取失败 %s: %s", future_map[future]["symbol"], exc)
    except Exception as exc:  # noqa: BLE001
        with _state_lock:
            _state["error"] = str(exc)
        logger.warning("[dashboard] 日线预热异常: %s", exc)
    finally:
        with _state_lock:
            _state["running"] = False
            _state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        with _trend_lock:
            _trend_cache = None
            _trend_cache_ts = 0.0
        logger.info(
            "[dashboard] 日线预热结束: 成功 %s / 失败 %s (触发: %s)",
            _state["done"], _state["failed"], trigger,
        )


def start_warmup(force: bool = False, trigger: str = "manual") -> dict:
    """启动后台预热。已在运行则直接返回当前状态。"""
    init_store()
    with _state_lock:
        if _state["running"]:
            return status()
    symbols = load_universe()
    if not symbols:
        return {"started": False, "reason": "universe_empty", **status()}

    if not force:
        # 只补齐缺失/过期标的：最近一次写入不在今天，或根数不足
        have = _symbols_with_fresh_bars()
        symbols = [s for s in symbols if s["symbol"] not in have]
    thread = threading.Thread(
        target=_run_warmup, args=(symbols, trigger), name="dashboard-warmup", daemon=True
    )
    thread.start()
    return {"started": True, "pending": len(symbols), **status()}


def _symbols_with_fresh_bars() -> set[str]:
    """已经写入了最新交易日数据的标的。"""
    try:
        with _connect() as conn:
            latest = conn.execute("SELECT MAX(date) AS d FROM bars").fetchone()["d"]
            if not latest:
                return set()
            rows = conn.execute(
                "SELECT DISTINCT symbol FROM bars WHERE date = ?", (latest,)
            ).fetchall()
            return {r["symbol"] for r in rows}
    except sqlite3.Error:
        return set()


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    try:
        snapshot["coverage"] = coverage()
    except Exception as exc:  # noqa: BLE001
        snapshot["coverage"] = {"error": str(exc)}
    return snapshot


# ---------------------------------------------------------------- 指标

def trend_metrics() -> dict:
    """按本地档案计算 MA 覆盖率与 60 日新高/新低（带缓存）。"""
    global _trend_cache, _trend_cache_ts
    with _trend_lock:
        if _trend_cache is not None and (time.monotonic() - _trend_cache_ts) < _TREND_TTL:
            return _trend_cache

    init_store()
    with _connect() as conn:
        dates = [
            r["date"] for r in conn.execute(
                "SELECT DISTINCT date FROM bars ORDER BY date DESC LIMIT ?", (_HISTORY_DAYS,)
            ).fetchall()
        ]
        if len(dates) < 5:
            result = {"available": False, "days": len(dates), "needed": _HISTORY_DAYS}
            with _trend_lock:
                _trend_cache, _trend_cache_ts = result, time.monotonic()
            return result
        date_set = set(dates)
        rows = conn.execute(
            "SELECT symbol, date, close, high, low FROM bars WHERE date >= ?", (min(date_set),)
        ).fetchall()

    by_symbol: dict[str, list[tuple[str, float, float, float]]] = {}
    for row in rows:
        try:
            by_symbol.setdefault(row["symbol"], []).append(
                (row["date"], float(row["close"]), float(row["high"]), float(row["low"]))
            )
        except (TypeError, ValueError):
            continue

    above = {5: 0, 20: 0, 60: 0}
    new_high = 0
    new_low = 0
    counted = 0
    for bars in by_symbol.values():
        bars.sort(key=lambda item: item[0])
        closes = [b[1] for b in bars]
        if len(closes) < 20:
            continue
        counted += 1
        last = closes[-1]
        for n in (5, 20, 60):
            if len(closes) >= n:
                ma = sum(closes[-n:]) / n
                if last >= ma:
                    above[n] = above.get(n, 0) + 1
        window = bars[-(_HISTORY_DAYS + 1):]
        if len(window) >= _HISTORY_DAYS + 1:
            prior = window[:-1][-_HISTORY_DAYS:]
            highs = [b[2] for b in prior]
            lows = [b[3] for b in prior]
            if last >= max(highs):
                new_high += 1
            if last <= min(lows):
                new_low += 1

    result = {
        "available": True,
        "days": len(dates),
        "needed": _HISTORY_DAYS,
        "counted": counted,
        "above_ma5": above.get(5, 0),
        "above_ma20": above.get(20, 0),
        "above_ma60": above.get(60, 0),
        "above_ma5_pct": (above.get(5, 0) / counted * 100) if counted else 0.0,
        "above_ma20_pct": (above.get(20, 0) / counted * 100) if counted else 0.0,
        "above_ma60_pct": (above.get(60, 0) / counted * 100) if counted else 0.0,
        "new_high": new_high,
        "new_low": new_low,
    }
    with _trend_lock:
        _trend_cache, _trend_cache_ts = result, time.monotonic()
    return result
