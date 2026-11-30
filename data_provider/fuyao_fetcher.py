# -*- coding: utf-8 -*-
"""扶摇（同花顺官方金融数据 API）在 DSA 中的 BaseFetcher 适配器。

定位：本类**默认不进入日线主 fallback 链**（见 base.py::_init_default_fetchers）。
理由：报告 16.1 明确「不建议盲目增加源」，且 P1 刚把生产库日线统一为单一
不复权口径；把一个新源塞进主链会静默改写历史 OHLC，从而改变历史结论。

它被 ``CrossSourceValidationService`` 按需实例化，作为「同口径独立基准」：
扶摇日线锁定 ``adjust=none``，与 DSA 主库的 ``price_adjustment=none`` 完全
同口径，可直接比 close 而不必先做复权归一（报告 16.4 第三行的前置条件）。

单位口径（与 DSA STANDARD_COLUMNS 对齐，勿照抄 TSP provider）:
- volume: 扶摇返回「股」，DSA 标准列也是「股」→ 直接透传，不做 floor(/100)。
- amount: 扶摇 turnover 为「元」，DSA 标准列也是「元」→ 直接透传。
- pct_chg: DSA 日线为百分数（与 Tushare daily 一致）→ close.pct_change()*100。
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime
from threading import RLock
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.core.price_adjustment import NONE
from .base import BaseFetcher, STANDARD_COLUMNS, normalize_stock_code
from .fuyao_client import (
    BASE_URL,
    FuyaoClient,
    FuyaoError,
    date_of_ms,
    ms_of_date,
    to_thscode,
)
from .realtime_types import RealtimeSource, UnifiedRealtimeQuote

logger = logging.getLogger(__name__)

_HIST_MAX_SPAN_MS = 3650 * 86_400_000
_HIST_INTERVAL_S = 0.12
_RAW_BAR_FIELDS = (
    "date_ms", "open_price", "high_price", "low_price",
    "close_price", "volume", "turnover",
)


class FuyaoFetcher(BaseFetcher):
    """扶摇数据源。仅在显式配置 FUYAO_API_KEY 后可用。"""

    name = "FuyaoFetcher"
    priority = 90
    # B2 声明契约：写入/读取路径据此判定为不复权，无需改 SOURCE_ADJUSTMENT 静态表。
    declared_price_adjustment = NONE
    declared_adjustment_basis = "fuyao:raw_daily_k(adjust=none)"

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = BASE_URL,
        timeout: float = 20.0,
        priority: int = 90,
    ) -> None:
        self._api_key = str(api_key or "").strip()
        self._base_url = base_url
        self._timeout = float(timeout)
        self.priority = int(priority)
        self._client: Optional[FuyaoClient] = None
        self._lock = RLock()
        # 实时快照缓存：code -> (monotonic_ts, quote)；监控轮询与单只查询共享同一份。
        self._realtime_cache: Dict[str, Tuple[float, UnifiedRealtimeQuote]] = {}
        self._realtime_lock = RLock()
        self._realtime_snapshot_at: float = 0.0
        self._realtime_server_ts: int = 0
        self.last_snapshot_stats: Dict[str, Any] = {"rows": 0, "count": 0, "at": None, "ms": 0}

    # ---- 可用性：Key 缺失一律不可用，绝不伪造数据 ----
    def is_available(self) -> bool:
        return bool(self._api_key)

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    def _get_client(self) -> FuyaoClient:
        with self._lock:
            if self._client is None:
                self._client = FuyaoClient(
                    api_key=self._api_key,
                    base_url=self._base_url,
                    timeout=self._timeout,
                )
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception as exc:  # noqa: BLE001 - best effort cleanup
                    logger.debug("[FuyaoFetcher] close failed: %s", exc)
                self._client = None

    def probe(self) -> Tuple[bool, str]:
        """先探后存：实探一次快照接口，不落盘、不写业务表。"""
        if not self.is_available():
            return False, "缺少 FUYAO_API_KEY"
        try:
            return self._get_client().probe()
        except FuyaoError as exc:
            return False, str(exc)

    # ---- BaseFetcher 契约 ----
    def _fetch_raw_data(
        self, stock_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        thscode = to_thscode(normalize_stock_code(stock_code))
        start_day = date.fromisoformat(start_date)
        end_day = date.fromisoformat(end_date)
        start_ms, end_ms = ms_of_date(start_day), ms_of_date(end_day)
        if start_ms > end_ms:
            raise FuyaoError(f"无效日期窗口: {start_date} ~ {end_date}")

        client = self._get_client()
        rows: List[Dict[str, Any]] = []
        cursor = start_ms
        while cursor <= end_ms:
            chunk_end = min(end_ms, cursor + _HIST_MAX_SPAN_MS - 1)
            rows.extend(
                client.historical_kline(thscode, cursor, chunk_end, adjust="none")
            )
            if cursor + _HIST_MAX_SPAN_MS <= end_ms:
                time.sleep(_HIST_INTERVAL_S)
            cursor = chunk_end + 1
        if not rows:
            raise FuyaoError(f"[{self.name}] 未获取到 {stock_code} 的日线数据")
        return pd.DataFrame(rows)

    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        """扶摇原始行 → DSA STANDARD_COLUMNS。单位差异见模块 docstring。"""
        if df is None or df.empty:
            return pd.DataFrame(columns=["code"] + STANDARD_COLUMNS)

        missing = [col for col in _RAW_BAR_FIELDS if col not in df.columns]
        if missing:
            raise FuyaoError(f"扶摇日K响应缺少必要字段: {missing}")

        out = pd.DataFrame(
            {
                "date": [date_of_ms(value) for value in df["date_ms"]],
                "open": pd.to_numeric(df["open_price"], errors="coerce"),
                "high": pd.to_numeric(df["high_price"], errors="coerce"),
                "low": pd.to_numeric(df["low_price"], errors="coerce"),
                "close": pd.to_numeric(df["close_price"], errors="coerce"),
                # 股 → 股（DSA 契约），不做 TSP 的 floor(/100)
                "volume": pd.to_numeric(df["volume"], errors="coerce"),
                # 元 → 元
                "amount": pd.to_numeric(df["turnover"], errors="coerce"),
            }
        )
        # DSA 日线 pct_chg 为百分数（与 Tushare daily 一致）
        out["pct_chg"] = out["close"].pct_change() * 100.0
        out["code"] = normalize_stock_code(stock_code)
        columns = ["code"] + STANDARD_COLUMNS
        return out[[col for col in columns if col in out.columns]]

    # ---- 跨源校验专用：返回未经 DSA 清洗的最原始收盘价 ----
    def get_raw_bars(
        self, code: str, start_date: str, end_date: str
    ) -> List[Dict[str, Any]]:
        """取扶摇原始不复权日线，供跨源比对。绝不写入 stock_daily。

        返回行：{date, close, open, high, low, volume(股), amount(元), thscode,
        adjustment: 'none', source: 'fuyao'}。日期非法或价格缺失的行直接丢弃，
        不做插值、不做复权归一。
        """
        raw = self._fetch_raw_data(code, start_date, end_date)
        thscode = to_thscode(normalize_stock_code(code))
        bars: List[Dict[str, Any]] = []
        for row in raw.to_dict("records"):
            day = date_of_ms(row.get("date_ms"))
            try:
                close = float(row.get("close_price"))
            except (TypeError, ValueError):
                continue
            if day is None or not (close > 0):
                continue
            bars.append(
                {
                    "date": day,
                    "close": close,
                    "open": _safe_float(row.get("open_price")),
                    "high": _safe_float(row.get("high_price")),
                    "low": _safe_float(row.get("low_price")),
                    "volume": _safe_float(row.get("volume")),
                    "amount": _safe_float(row.get("turnover")),
                    "thscode": thscode,
                    "adjustment": NONE,
                    "source": "fuyao",
                }
            )
        bars.sort(key=lambda item: item["date"])
        return bars

    # ---- 实时行情：单只 / 批量 / 全市场快照（移植自 TSP fuyao 插件快照链路） ----
    # 扶摇快照单次可覆盖 6000 个代码，因此「全市场一次请求」即可完成实时监控一轮，
    # 无需像 TSP 那样分页。缓存 TTL 与上游轮询间隔一致，避免重复打接口。
    _REALTIME_TTL_S = 5.0

    def get_realtime_quote(self, stock_code: str) -> Optional[UnifiedRealtimeQuote]:
        """单只实时快照。命中共享缓存则直接返回，否则按 thscodes 精确取一只。"""
        code = normalize_stock_code(stock_code)
        cached = self._realtime_cached(code)
        if cached is not None:
            return cached
        thscode = to_thscode(code)
        rows, _total, server_ts = self._get_client().snapshot_many([thscode])
        quotes = self._ingest_snapshot(rows, server_ts)
        quote = quotes.get(code)
        if quote is None:
            raise FuyaoError(f"[{self.name}] 快照中没有 {code} 的有效报价")
        return self._realtime_cached(code) or quote

    def get_realtime_quotes_all(self) -> Dict[str, UnifiedRealtimeQuote]:
        """全市场实时快照（一次请求），返回 code -> quote，并刷新共享缓存。"""
        started = time.monotonic()
        rows, total, server_ts = self._get_client().snapshot_all()
        quotes = self._ingest_snapshot(rows, server_ts)
        with self._realtime_lock:
            self.last_snapshot_stats = {
                "rows": len(rows),
                "count": len(quotes),
                "total": int(total or 0),
                "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "ms": int((time.monotonic() - started) * 1000),
                "server_ts": int(server_ts or 0),
            }
        return quotes

    def get_realtime_quotes(
        self, stock_codes: List[str]
    ) -> Dict[str, UnifiedRealtimeQuote]:
        """按指定清单取实时快照（单次请求，≤6000 只）。"""
        type_codes: List[str] = []
        for stock_code in stock_codes or []:
            try:
                type_codes.append(to_thscode(normalize_stock_code(stock_code)))
            except ValueError:
                continue
        if not type_codes:
            return {}
        rows, _total, server_ts = self._get_client().snapshot_many(type_codes)
        return self._ingest_snapshot(rows, server_ts)

    def prefetch_realtime_quotes(
        self, stock_codes: List[str], batch_size: int = 6000
    ) -> int:
        """批量预取：>=2000 只时走全市场快照，否则按清单精确请求。"""
        codes = list(stock_codes or [])
        if not codes:
            return 0
        if len(codes) >= 2000:
            return len(self.get_realtime_quotes_all())
        return len(self.get_realtime_quotes(codes))

    def _realtime_cached(self, code: str) -> Optional[UnifiedRealtimeQuote]:
        if self._REALTIME_TTL_S <= 0:
            return None
        with self._realtime_lock:
            item = self._realtime_cache.get(code)
        if item is None:
            return None
        if time.monotonic() - item[0] > self._REALTIME_TTL_S:
            return None
        return item[1]

    def _ingest_snapshot(
        self, rows: List[Dict[str, Any]], server_ts: int
    ) -> Dict[str, UnifiedRealtimeQuote]:
        """快照行 → UnifiedRealtimeQuote，并写入共享缓存（口径见模块 docstring）。"""
        now = time.monotonic()
        provider_iso = _ms_to_local_iso(server_ts)
        name_map = _code_name_map()
        quotes: Dict[str, UnifiedRealtimeQuote] = {}
        fresh: Dict[str, Tuple[float, UnifiedRealtimeQuote]] = {}
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            code = str(row.get("ticker") or "").strip()
            if len(code) != 6 or not code.isdigit():
                thscode = str(row.get("thscode") or "")
                code = thscode.split(".")[0]
            if len(code) != 6 or not code.isdigit():
                continue
            price = _safe_float(row.get("last_price"))
            if price is None or price <= 0:
                continue
            change_pct = _safe_float(row.get("price_change_ratio_pct"))
            change_amount = _safe_float(row.get("price_change"))
            volume = _safe_float(row.get("volume"))
            quote = UnifiedRealtimeQuote(
                code=code,
                name=str(row.get("name") or name_map.get(code) or ""),
                source=RealtimeSource.FUYAO,
                market="cn",
                currency="CNY",
                fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                provider_timestamp=provider_iso,
                data_quality="ok",
                price=price,
                change_pct=change_pct,          # 百分数口径，与 DSA 一致，不 /100
                change_amount=change_amount,
                volume=int(volume) if volume is not None else None,  # 股，直接透传
                amount=_safe_float(row.get("turnover")),             # 元
                open_price=_safe_float(row.get("open_price")),
                high=_safe_float(row.get("high_price") or row.get("highest_price")),
                low=_safe_float(row.get("low_price") or row.get("lowest_price")),
                pre_close=_safe_float(row.get("prev_price") or row.get("prev_close_price")),
            )
            quotes[code] = quote
            fresh[code] = (now, quote)
        with self._realtime_lock:
            self._realtime_cache.update(fresh)
            self._realtime_snapshot_at = now
            self._realtime_server_ts = int(server_ts or 0)
        return quotes

    # ---- 官方财务与交易日能力（已移植，默认不启用，见报告 16.9） ----
    def get_financial_statements(
        self, code: str, stmt: str = "income", limit: int = 1
    ) -> List[Dict[str, Any]]:
        return self._get_client().financial_statements(
            stmt, to_thscode(normalize_stock_code(code)), limit=limit
        )

    def get_trading_days(self) -> List[date]:
        days = []
        for row in self._get_client().trading_days():
            day = date_of_ms(row.get("date_ms"))
            if day is not None:
                days.append(day)
        return sorted(set(days))


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_NAME_MAP_CACHE: Dict[str, Any] = {}


def _code_name_map() -> Dict[str, str]:
    """code → 名称（来自标的池 stocks.index.json，扶摇快照本身不返回名称）。"""
    if "map" in _NAME_MAP_CACHE:
        return _NAME_MAP_CACHE["map"]
    mapping: Dict[str, str] = {}
    try:
        from src.services.dashboard_universe import load_universe

        for item in load_universe() or []:
            code = str(item.get("code") or "")
            name = str(item.get("name") or "").strip()
            if code and name:
                mapping[code] = name
    except Exception as exc:  # noqa: BLE001 - 名称只做展示，失败不阻断报价
        logger.debug("[FuyaoFetcher] 名称映射不可用: %s", exc)
    _NAME_MAP_CACHE["map"] = mapping
    return mapping


def _ms_to_local_iso(value: Any) -> Optional[str]:
    """扶摇快照 timestamp(ms) → 本地时区 ISO 时间；非法值返回 None，不伪造时间。"""
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None
