# -*- coding: utf-8 -*-
"""扶摇 / 同花顺官方金融数据 API 的 REST 客户端（移植自 tick-stock-panel）。

移植来源（shy3130/tick-stock-panel @ main）:
- packages/tivelo-data/src/tivelo_data/legacy/fuyao_history.py  (信封 + 历史日K)
- backend/app/plugins/fuyao/client.py                          (快照/财务/特色端点)
- backend/app/plugins/fuyao/provider.py                        (单位与时间口径规则)
- backend/app/plugins/fuyao/plugin.yaml                        (FUYAO_API_KEY 契约)

架构差异说明（重要，不可照抄 TSP 代码）:
- TSP 是 Polars + 插件 Provider，DSA 是 Pandas + ``BaseFetcher``；本模块只移植
  「HTTP 协议 + 口径知识」，不移植 Polars / dump 下载 / provider 注册表。
- TSP 内部日K契约 volume 单位为「手」，故 provider 做 floor(股/100)；DSA 的
  ``STANDARD_COLUMNS.volume`` 单位为「股」（见 tushare_fetcher.py:854-878，
  Tushare 的 vol(手) 会 ×100 转为股）。因此 DSA 侧 **直接透传扶摇的股**，
  由 fuyao_fetcher.py 处理，绝不在此处换算。
- TSP 把实时涨跌幅百分数(1.74) 转小数(0.0174)；DSA 日线 ``pct_chg`` 是百分数
  （与 Tushare daily 一致），因此 DSA 侧按百分数计算，不做 /100。

TSP 实测铁律（不得凭字段名推断）:
1. 日线必须显式 ``adjust="none"``：服务端默认 forward，官方前复权序列在事件间
   存在逐日漂移，禁止用于原始价。
2. 所有 ``*ms`` 字段为北京时间零点（= UTC 前一日 16:00），换算需 +8h。
3. 响应信封 ``{code, message, data}``；code 非 0 即失败，不做启发式兜底。
4. ``thscode`` 需带交易所后缀：600519.SH / 000001.SZ / 920748.BJ。
"""
from __future__ import annotations

import calendar
import logging
import time
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://fuyao.aicubes.cn"
HISTORICAL_BATCH_LIMIT = 10
_SH_MS = 28_800_000
_SH_OFFSET_SECONDS = 28_800
_SNAPSHOT_MAX_PAGES = 50
_PAGE_INTERVAL_S = 0.15

_STATEMENT_ENDPOINTS = {
    "income": "income-statements",
    "balance_sheet": "balance-sheets",
    "cash_flow": "cash-flow-statements",
}


class FuyaoError(Exception):
    """扶摇接口错误：配置缺失 / 网络失败 / 信封 code != 0 / 响应契约不符。"""

    def __init__(
        self,
        message: str = "",
        *,
        code: Any = None,
        api_message: str = "",
        status: Optional[int] = None,
        transport: bool = False,
        retry_after: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.api_message = api_message
        self.status = status
        self.transport = transport
        self.retry_after = retry_after


class FuyaoUnknownSymbolError(FuyaoError):
    """单标的历史接口明确拒绝当前代码；不代表整个数据源不可用。"""

    def __init__(self, symbol: str, message: str) -> None:
        super().__init__(message, code=1002, api_message=f"Unknown thscode: {symbol}")
        self.symbol = symbol


def to_thscode(code: str) -> str:
    """DSA 六位 A 股代码 → 扶摇 thscode（带交易所后缀）。不猜测非六位代码。"""
    digits = "".join(ch for ch in str(code or "").strip() if ch.isdigit())
    if len(digits) != 6:
        raise ValueError(f"invalid A-share code for fuyao: {code!r}")
    # 北交所代码必须先判：92xxxx 首位也是 9，否则会被误判成沪市。
    # 规则与 data_provider/base.py::is_bse_code 一致；900xxx 是沪 B 股，落 SH。
    if digits.startswith(("92", "43", "81", "82", "83", "87", "88")):
        return f"{digits}.BJ"
    if digits[0] in ("6", "5", "9"):
        return f"{digits}.SH"
    if digits[0] in ("0", "1", "3", "2"):
        return f"{digits}.SZ"
    if digits[0] in ("4", "8"):
        return f"{digits}.BJ"
    raise ValueError(f"unsupported A-share code prefix for fuyao: {code!r}")


def ms_of_date(day: date) -> int:
    """交易日 → 扶摇 start/end 口径的 ms（该日上海零点，不依赖本机时区）。"""
    return (calendar.timegm(day.timetuple()) - _SH_OFFSET_SECONDS) * 1000


def date_of_ms(value: Any) -> Optional[date]:
    """扶摇 *ms（上海零点）→ 交易日。None/非法值返回 None，不伪造日期。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return None
    try:
        return datetime.fromtimestamp((ms + _SH_MS) // 1000, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


class FuyaoClient:
    """扶摇 REST 客户端（httpx.Client 可并发复用；调用方负责 close）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str = BASE_URL,
        timeout: float = 20.0,
    ) -> None:
        key = str(api_key or "").strip()
        if not key:
            raise FuyaoError("未配置 FUYAO_API_KEY")
        self.last_server_ts = 0
        self._http = httpx.Client(
            base_url=base_url,
            headers={"X-api-key": key},
            timeout=timeout,
        )

    def close(self) -> None:
        self._http.close()

    # ---- 内部：信封解包 ----
    def _get(self, path: str, params: Dict[str, Any]) -> Any:
        """GET + 统一信封解包。任何异常都抛 FuyaoError，不返回半截数据。"""
        try:
            resp = self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise FuyaoError(f"网络请求失败: {exc}", transport=True) from exc
        if resp.status_code != 200:
            raw_delay = resp.headers.get("Retry-After", "")
            raise FuyaoError(
                f"HTTP {resp.status_code}: {path}",
                status=resp.status_code,
                retry_after=int(raw_delay)
                if raw_delay.isascii() and raw_delay.isdigit() and len(raw_delay) < 9
                else None,
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise FuyaoError(f"响应不是 JSON: {path}") from exc
        if not isinstance(payload, dict) or "code" not in payload:
            raise FuyaoError(f"扶摇响应信封无效（缺少 code）: {path}")
        code = payload.get("code")
        if code not in (0, "0", None):
            message = payload.get("message", "")
            raise FuyaoError(
                f"扶摇接口错误 code={code}: {message} ({path})",
                code=code,
                api_message=message if isinstance(message, str) else "",
            )
        data = payload.get("data")
        if data is None:
            return {}
        return data

    # ---- Key 先探后存（对齐 TSP probe_api_key 语义，不落盘） ----
    def probe(self) -> Tuple[bool, str]:
        try:
            self.snapshot_page(limit=1)
            return True, "ok"
        except FuyaoError as exc:
            return False, f"Key 无效或网络失败: {exc}"

    # ---- 快照 ----
    def snapshot_page(
        self, limit: int = 6000, offset: int = 0
    ) -> Tuple[List[Dict[str, Any]], int, int]:
        """一页 A 股快照。返回 (rows, total, server_ts_ms)。

        TSP 实测响应为 data={timestamp, total, item}；官方文档示例为
        {count, data}。两者兼容，以实测为准。
        """
        data = self._get(
            "/api/a-share/prices/snapshot", {"limit": int(limit), "offset": int(offset)}
        )
        if not isinstance(data, dict):
            raise FuyaoError("扶摇快照 data 不是对象")
        try:
            self.last_server_ts = int(data.get("timestamp") or 0)
        except (TypeError, ValueError):
            self.last_server_ts = 0
        rows = data.get("item")
        if not isinstance(rows, list):
            rows = data.get("data") if isinstance(data.get("data"), list) else []
        raw_total = data.get("total")
        if raw_total is None:
            raw_total = data.get("count") or 0
        try:
            total = int(raw_total or 0)
        except (TypeError, ValueError):
            total = 0
        return rows, total, self.last_server_ts

    def snapshot_many(
        self, thscodes: List[str]
    ) -> Tuple[List[Dict[str, Any]], int, int]:
        """按 thscodes 精确取快照（单次 ≤6000 个代码，实测 5584 只全市场一页返回）。

        用于：单只实时报价（传 1 个代码）与批量预取（传全市场代码）。
        ``thscodes`` 为空时退化为整表分页（snapshot_all）。
        """
        wanted = [str(code).strip() for code in thscodes if str(code or "").strip()]
        if not wanted:
            return self.snapshot_all()
        rows, total, ts = self.snapshot_page_by_codes(wanted)
        return rows, total, ts

    def snapshot_page_by_codes(
        self, thscodes: List[str]
    ) -> Tuple[List[Dict[str, Any]], int, int]:
        clipped = thscodes[:6000]
        data = self._get(
            "/api/a-share/prices/snapshot",
            {"thscodes": ",".join(clipped), "limit": len(clipped)},
        )
        if not isinstance(data, dict):
            raise FuyaoError("扶摇快照 data 不是对象")
        try:
            self.last_server_ts = int(data.get("timestamp") or 0)
        except (TypeError, ValueError):
            self.last_server_ts = 0
        rows = data.get("item")
        if not isinstance(rows, list):
            rows = data.get("data") if isinstance(data.get("data"), list) else []
        try:
            total = int(data.get("total") or data.get("count") or len(rows))
        except (TypeError, ValueError):
            total = len(rows)
        return rows, total, self.last_server_ts

    def snapshot_all(self, limit: int = 6000) -> Tuple[List[Dict[str, Any]], int, int]:
        """全市场快照（自动分页拼齐）。返回 (rows, total, server_ts_ms)。"""
        rows_all: List[Dict[str, Any]] = []
        offset = 0
        total = 0
        ts = 0
        for _ in range(_SNAPSHOT_MAX_PAGES):
            rows, total, ts = self.snapshot_page(limit=limit, offset=offset)
            rows_all.extend(rows)
            offset += len(rows)
            if not rows or offset >= total:
                break
            time.sleep(_PAGE_INTERVAL_S)
        return rows_all, total, ts

    # ---- 指数快照（必须显式 thscodes，实测 ≤627 个） ----
    def index_snapshot(
        self, thscodes: List[str]
    ) -> Tuple[List[Dict[str, Any]], int]:
        wanted = [str(code).strip() for code in thscodes if str(code or "").strip()]
        if not wanted:
            raise FuyaoError("指数快照必须显式传入 thscodes")
        data = self._get(
            "/api/a-share-index/prices/snapshot",
            {"thscodes": ",".join(wanted[:627])},
        )
        if not isinstance(data, dict):
            raise FuyaoError("扶摇指数快照 data 不是对象")
        try:
            ts = int(data.get("timestamp") or 0)
        except (TypeError, ValueError):
            ts = 0
        rows = data.get("item") if isinstance(data.get("item"), list) else []
        return rows, ts

    # ---- 历史日K（原始价） ----
    def historical_kline(
        self,
        thscode: str,
        start_ms: int,
        end_ms: int,
        adjust: str = "none",
    ) -> List[Dict[str, Any]]:
        """单标的日K（interval=1d）。单次窗口 ≤10 年，超出由调用方分片。

        ``adjust`` 只允许 "none"：服务端默认 forward 且官方前复权序列有逐日漂移，
        DSA 的单一不复权口径不接受它。
        """
        if adjust != "none":
            raise FuyaoError(f"扶摇日K口径被拒绝: adjust={adjust!r} (仅允许 none)")
        try:
            data = self._get(
                "/api/a-share/prices/historical",
                {
                    "thscode": thscode,
                    "interval": "1d",
                    "adjust": "none",
                    "start": int(start_ms),
                    "end": int(end_ms),
                },
            )
        except FuyaoError as err:
            if (
                str(err.code) == "1002"
                and err.api_message.strip() == f"Unknown thscode: {thscode}"
            ):
                raise FuyaoUnknownSymbolError(thscode, str(err)) from err
            raise
        if not isinstance(data, dict):
            raise FuyaoError("单标的历史日K data 不是对象")
        rows = data.get("item")
        if not isinstance(rows, list):
            raise FuyaoError("单标的历史日K缺少有效行集")
        return rows

    def historical_kline_batch(
        self, thscodes: List[str], start_ms: int, end_ms: int
    ) -> Dict[str, List[Dict[str, Any]]]:
        """股票原始日K，每次最多 10 只。严格校验响应契约后再返回。

        批量端点默认前复权，必须同时锁定请求与响应的 none/1d 契约；
        拒绝未知分组、重复分组、缺字段、越窗日期，避免把错资产或复权价
        写进不复权序列（移植自 TSP 的同名方法）。
        """
        if not thscodes:
            return {}
        if len(thscodes) > HISTORICAL_BATCH_LIMIT:
            raise FuyaoError("批量历史日K每次最多10个代码")
        data = self._get(
            "/api/a-share/prices/historical-batch",
            {
                "thscodes": ",".join(thscodes),
                "interval": "1d",
                "adjust": "none",
                "start": int(start_ms),
                "end": int(end_ms),
            },
        )
        if (
            not isinstance(data, dict)
            or data.get("interval") != "1d"
            or data.get("adjust") != "none"
        ):
            raise FuyaoError("批量历史日K响应未确认不复权日线口径")
        groups = data.get("item")
        if not isinstance(groups, list):
            raise FuyaoError("批量历史日K缺少有效分组")
        required = {
            "date_ms", "open_price", "high_price", "low_price",
            "close_price", "volume", "turnover",
        }
        wanted = set(thscodes)
        out: Dict[str, List[Dict[str, Any]]] = {}
        for group in groups:
            if not isinstance(group, dict):
                raise FuyaoError("批量历史日K分组格式异常")
            symbol, bars = group.get("thscode"), group.get("item")
            if (
                not isinstance(symbol, str)
                or symbol not in wanted
                or symbol in out
                or not isinstance(bars, list)
            ):
                raise FuyaoError("批量历史日K返回未知、重复或无效分组")
            for bar in bars:
                if not isinstance(bar, dict) or not required.issubset(bar):
                    raise FuyaoError(f"批量历史日K记录缺少必要字段: {symbol}")
                timestamp = bar["date_ms"]
                if (
                    isinstance(timestamp, bool)
                    or not isinstance(timestamp, int)
                    or not start_ms <= timestamp <= end_ms
                ):
                    raise FuyaoError(f"批量历史日K日期无效或超出请求窗口: {symbol}")
            out[symbol] = bars
        return out

    # ---- 财务（官方三表 + 指标） ----
    def financial_statements(
        self, stmt: str, thscode: str, limit: int = 1
    ) -> List[Dict[str, Any]]:
        endpoint = _STATEMENT_ENDPOINTS.get(stmt)
        if endpoint is None:
            raise FuyaoError(f"未知财务报表类型: {stmt}")
        data = self._get(
            f"/api/a-share/financials/{endpoint}",
            {
                "thscode": thscode,
                "period": "quarterly",
                "limit": max(1, min(20, int(limit))),
            },
        )
        rows = data.get("item") if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else []

    def financial_indicators(
        self, thscode: str, report: str
    ) -> List[Dict[str, Any]]:
        data = self._get(
            "/api/a-share/financials/indicators",
            {"thscode": thscode, "report": report},
        )
        abilities = data.get("abilities") if isinstance(data, dict) else None
        return abilities if isinstance(abilities, list) else []

    # ---- 交易日 ----
    def trading_days(self) -> List[Dict[str, Any]]:
        data = self._get("/api/a-share/calendar/trading-days", {})
        rows = data.get("item") if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else []
