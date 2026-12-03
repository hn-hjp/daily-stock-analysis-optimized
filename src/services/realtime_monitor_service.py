# -*- coding: utf-8 -*-
"""
===================================
行情实时监控 · 同花顺（扶摇）数据源
===================================

移植自 tick-stock-panel（shy3130/tick-stock-panel）的实时快照轮询链路：
``backend/app/plugins/fuyao/provider.py`` 的 snapshot 能力
+ TSP 的「全市场实时快照 + 涨速」看板口径。

设计要点（与 TSP 的差异）：
- TSP 用 Polars 落盘分钟快照；DSA 这里只做**进程内内存快照 + 轮询统计**，
  不写业务库、不改动 ``stock_daily``，避免污染 P1 的不复权口径。
- 扶摇一次快照可覆盖 6000 个代码（实测全市场 5584 只、约 1.4s/轮），
  因此一轮监控 = 一次 HTTP 请求，不做分页轮转。
- 仅在 A 股连续竞价时段内轮询（09:15–11:35 / 12:55–15:10），
  其余时间进入 idle 并每隔 30s 重新检查时段，避免无效消耗。

对外契约（供 ``api/v1/endpoints/dashboard.py`` 使用）：
- ``start(interval=None)`` / ``stop()``：启停轮询线程（幂等）。
- ``status()``：监控状态（是否运行、轮询间隔、延迟、覆盖率、错误）。
- ``snapshot()``：最新一轮 code -> UnifiedRealtimeQuote。
- ``movers(limit)``：涨幅榜 / 跌幅榜 / 涨速榜（相对上一轮的变化）。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.config import get_config

logger = logging.getLogger(__name__)

# 连续竞价窗口（含集合竞价与收盘集合竞价尾巴）
_SESSION_WINDOWS = (
    (dtime(9, 15), dtime(11, 35)),
    (dtime(12, 55), dtime(15, 10)),
)
_IDLE_RECHECK_SECONDS = 30.0
_MIN_INTERVAL_SECONDS = 2.0

try:  # 交易所时区固定为北京时间，不依赖本机 TZ（本机实测为 UTC）
    from zoneinfo import ZoneInfo

    _CN_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001 - 极端环境缺 tzdata 时退化为固定 +8
    _CN_TZ = timezone(timedelta(hours=8))


def _cn_now() -> datetime:
    """北京时间 aware datetime（不随本机时区变化）。"""
    return datetime.now(_CN_TZ)


def is_monitor_session(now: Optional[datetime] = None) -> bool:
    """当前是否处于 A 股连续竞价时段（周一至周五）。

    ``now`` 带时区时按其本地墙钟判定（``.time()`` 会保留 tzinfo，
    因此先归零再比较，避免 aware/naive 混比抛 TypeError）。
    """
    now = now or _cn_now()
    if now.weekday() >= 5:
        return False
    clock = now.time().replace(tzinfo=None)
    return any(start <= clock <= end for start, end in _SESSION_WINDOWS)


class RealtimeMonitorService:
    """同花顺（扶摇）行情实时监控：单线程轮询 + 内存快照 + 涨速统计。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._interval = self._config_interval()
        self._quotes: Dict[str, Any] = {}
        self._prev_pct: Dict[str, float] = {}
        self._movers: Dict[str, List[Dict[str, Any]]] = {"gainers": [], "losers": [], "speed": []}
        self._state: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "polls": 0,
            "errors": 0,
            "last_poll_at": None,
            "last_latency_ms": None,
            "last_error": None,
            "count": 0,
            "total": 0,
            "server_ts": 0,
            "started_at": None,
            "uptime_seconds": 0,
        }
        self._fetcher = None
        # 健康表写入节流：监控每 5s 一轮轮询，全量记录会瞬间膨胀；
        # source-health 只需体现「扶摇在持续可用」，因此每分钟最多一条。
        self._last_health_record_at = 0.0
        # 本机时钟可能与交易所时钟存在偏差（本机实测曾落后约 6.5 小时），
        # 因此交易时段判定以「扶摇返回的服务器时间戳」为准：
        # offset = server_ts - 本机时间，决定 session 时先把本机时间校正后再判定。
        self._clock_offset_ms: Optional[float] = None
        self._clock_probe_at: float = 0.0

    # ------------------------------------------------------------ 配置与客户端
    @staticmethod
    def _config_interval() -> float:
        try:
            value = float(getattr(get_config(), "fuyao_monitor_interval_seconds", 5.0) or 5.0)
        except Exception:  # noqa: BLE001
            value = 5.0
        return max(_MIN_INTERVAL_SECONDS, value)

    def _get_fetcher(self):
        if self._fetcher is not None:
            return self._fetcher
        cfg = get_config()
        api_key = (getattr(cfg, "fuyao_api_key", None) or "").strip()
        if not api_key:
            raise RuntimeError("缺少 FUYAO_API_KEY，无法开启同花顺实时监控")
        from data_provider.fuyao_fetcher import FuyaoFetcher

        self._fetcher = FuyaoFetcher(
            api_key=api_key,
            base_url=getattr(cfg, "fuyao_base_url", "https://fuyao.aicubes.cn"),
            timeout=getattr(cfg, "fuyao_timeout_seconds", 20.0),
        )
        return self._fetcher

    # ------------------------------------------------------------ 启停
    def start(self, interval: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            if interval is not None:
                self._interval = max(_MIN_INTERVAL_SECONDS, float(interval))
            if self._thread is not None and self._thread.is_alive():
                return self.status()
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, name="fuyao-realtime-monitor", daemon=True
            )
            self._state["running"] = True
            self._state["phase"] = "starting"
            self._state["started_at"] = _cn_now().isoformat(timespec="seconds")
            self._thread.start()
        logger.info("[realtime monitor] started interval=%ss", self._interval)
        return self.status()

    def stop(self, timeout: float = 3.0) -> Dict[str, Any]:
        with self._lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            self._thread = None
            self._state["running"] = False
            self._state["phase"] = "stopped"
        logger.info("[realtime monitor] stopped")
        return self.status()

    # ------------------------------------------------------------ 状态与快照
    def status(self) -> Dict[str, Any]:
        with self._lock:
            state = dict(self._state)
            state["enabled"] = bool((getattr(get_config(), "fuyao_api_key", None) or "").strip())
            state["interval_seconds"] = self._interval
            market_now = self._market_now()
            state["session_active"] = is_monitor_session(market_now)
            state["market_time"] = market_now.isoformat(timespec="seconds")
            state["local_time"] = _cn_now().isoformat(timespec="seconds")
            state["clock_offset_seconds"] = (
                round(self._clock_offset_ms / 1000, 1) if self._clock_offset_ms is not None else None
            )
            state["source"] = "同花顺扶摇（fuyao.aicubes.cn）"
            state["coverage"] = (
                round(state.get("count", 0) / state["total"] * 100, 2) if state.get("total") else 0.0
            )
            if state.get("started_at"):
                try:
                    started = datetime.fromisoformat(state["started_at"])
                    state["uptime_seconds"] = int((_cn_now() - started).total_seconds())
                except Exception:  # noqa: BLE001
                    state["uptime_seconds"] = 0
            return state

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._quotes)

    def quotes_for(self, codes: List[str]) -> Dict[str, Any]:
        wanted = {str(code).strip() for code in codes or [] if str(code or "").strip()}
        with self._lock:
            items = {code: q for code, q in self._quotes.items() if code in wanted}
        # 快照只覆盖部分代码时，补齐其余代码，避免批量接口静默缺项
        missing = wanted - set(items)
        if missing:
            fetched = self._get_fetcher().get_realtime_quotes(list(missing)) or {}
            items.update({code: quote for code, quote in fetched.items() if code in missing})
        return items

    def movers(self, limit: int = 20) -> Dict[str, List[Dict[str, Any]]]:
        with self._lock:
            return {key: list(value[:limit]) for key, value in self._movers.items()}

    # ------------------------------------------------------------ 内部轮询
    def _market_now(self) -> datetime:
        """校正后的交易所时间（带时区；拿不到服务器时间时退回本机墙钟）。

        注意本机系统时区可能是 UTC（``datetime.now()`` 会给出 UTC 墙钟），
        因此基准统一用 ``datetime.now().astimezone()``（本地时区 aware）。
        """
        now = _cn_now()
        if self._clock_offset_ms is None:
            return now
        return now + timedelta(milliseconds=self._clock_offset_ms)

    def _update_clock_offset(self, server_ts: int) -> None:
        if not server_ts:
            return
        offset = float(server_ts) - time.time() * 1000
        # 偏差小于 1s 视为无偏差，避免抖动；超过 ±30 分钟直接采信服务器时间。
        self._clock_offset_ms = offset if abs(offset) > 1000 else 0.0

    def _probe_clock(self) -> None:
        """空闲期用一次极轻量指数快照对齐时钟（只取 1 个指数）。"""
        if time.monotonic() - self._clock_probe_at < 20:
            return
        self._clock_probe_at = time.monotonic()
        try:
            from data_provider.fuyao_client import FuyaoClient

            cfg = get_config()
            client = FuyaoClient(
                api_key=(getattr(cfg, "fuyao_api_key", None) or "").strip(),
                base_url=getattr(cfg, "fuyao_base_url", "https://fuyao.aicubes.cn"),
                timeout=8.0,
            )
            try:
                _rows, ts = client.index_snapshot(["000001.SH"])
            finally:
                client.close()
            self._update_clock_offset(ts)
        except Exception as exc:  # noqa: BLE001 - 对齐失败只记录，不影响轮询
            logger.debug("[realtime monitor] clock probe failed: %s", exc)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            if self._clock_offset_ms is None:
                self._probe_clock()
            if not is_monitor_session(self._market_now()):
                with self._lock:
                    self._state["phase"] = "idle"
                self._stop_event.wait(_IDLE_RECHECK_SECONDS)
                continue
            with self._lock:
                self._state["phase"] = "polling"
            self._poll_once()
            elapsed = time.monotonic() - started
            self._stop_event.wait(max(0.2, self._interval - elapsed))

    def _poll_once(self) -> None:
        started = time.monotonic()
        try:
            quotes = self._get_fetcher().get_realtime_quotes_all()
            stats = getattr(self._get_fetcher(), "last_snapshot_stats", {}) or {}
            self._update_clock_offset(int(stats.get("server_ts") or 0))
            pct_now = {
                code: quote.change_pct
                for code, quote in quotes.items()
                if quote is not None and quote.change_pct is not None
            }
            rows = [
                {
                    "code": code,
                    "name": quote.name or "",
                    "price": quote.price,
                    "change_pct": quote.change_pct,
                    "amount": quote.amount,
                    "volume": quote.volume,
                }
                for code, quote in quotes.items()
            ]
            gainers = sorted(rows, key=lambda r: r["change_pct"] or 0, reverse=True)[:20]
            losers = sorted(rows, key=lambda r: r["change_pct"] or 0)[:20]
            with self._lock:
                prev = self._prev_pct
            speed_rows = []
            for row in rows:
                before = prev.get(row["code"])
                after = row["change_pct"]
                if before is None or after is None:
                    continue
                delta = after - before
                if abs(delta) < 0.05:
                    continue
                speed_rows.append({**row, "speed": delta})
            speed_rows.sort(key=lambda r: r["speed"], reverse=True)
            with self._lock:
                self._quotes = quotes
                self._prev_pct = pct_now
                self._movers = {
                    "gainers": gainers,
                    "losers": losers,
                    "speed": speed_rows[:20],
                }
                self._state.update(
                    {
                        "polls": self._state["polls"] + 1,
                        "phase": "polling",
                        "last_poll_at": _cn_now().isoformat(timespec="seconds"),
                        "last_latency_ms": int((time.monotonic() - started) * 1000),
                        "last_error": None,
                        "count": len(quotes),
                        "total": int(stats.get("total") or len(quotes)),
                        "server_ts": int(stats.get("server_ts") or 0),
                    }
                )
            self._record_health(
                success=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                record_count=len(quotes),
            )
        except Exception as exc:  # noqa: BLE001 - 轮询失败必须存活并记录
            with self._lock:
                self._state["errors"] = self._state["errors"] + 1
                self._state["last_error"] = f"{type(exc).__name__}: {exc}"
                self._state["phase"] = "error"
            logger.warning("[realtime monitor] poll failed: %s", exc)
            self._record_health(
                success=False,
                latency_ms=int((time.monotonic() - started) * 1000),
                error_message=str(exc),
            )

    def _record_health(
        self,
        *,
        success: bool,
        latency_ms: int,
        record_count: Optional[int] = None,
        error_message: Optional[str] = None,
    ) -> None:
        """把扶摇全市场快照的可用性写入 provider 健康表（每分钟最多一条）。"""
        now = time.monotonic()
        if now - self._last_health_record_at < 60.0:
            return
        self._last_health_record_at = now
        try:
            from src.services.run_diagnostics import record_provider_health

            record_provider_health(
                data_type="realtime_quote",
                provider="FuyaoFetcher",
                operation="get_realtime_quotes_all",
                success=success,
                latency_ms=latency_ms,
                error_type=None if success else "monitor_poll_error",
                error_message=error_message,
                record_count=record_count,
            )
        except Exception as exc:  # noqa: BLE001 - 观测失败不影响轮询
            logger.debug("[realtime monitor] health record skipped: %s", exc)


_monitor: Optional[RealtimeMonitorService] = None
_monitor_lock = threading.Lock()


def get_monitor() -> RealtimeMonitorService:
    global _monitor
    with _monitor_lock:
        if _monitor is None:
            _monitor = RealtimeMonitorService()
        return _monitor


def start_monitor(interval: Optional[float] = None) -> Dict[str, Any]:
    return get_monitor().start(interval=interval)


def stop_monitor() -> Dict[str, Any]:
    return get_monitor().stop()


def monitor_status() -> Dict[str, Any]:
    return get_monitor().status()
