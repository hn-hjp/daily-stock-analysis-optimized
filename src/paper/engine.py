# -*- coding: utf-8 -*-
"""模拟盘运行时引擎：盘中撮合 / 自动跟单 / 盘后结算 / 实时估值。

对应原版 tick-stock-panel 的 paper intraday hook + auto follow + minute scheduler：
- 盘中（CN 交易时段）每 5s 取同花顺监控快照（缺失标的用数据源单只补取），
  撮合账户内 ``market`` 即时单；
- 每 60s 拉取新的告警触发（alert_triggers）与新的选股入选（screening_runs），
  交给 auto_rules 生成次日开盘单；
- 收盘后（≥15:05，交易日）对每个账户跑一次 ``settle_day``（幂等，重跑安全）。

Web 打开期间另提供 HTTP 接口可直接触发 settle / 实时估值（见 api/v1/endpoints/paper.py）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.paper import auto_rules
from src.paper import domain as paper

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))
_TRADING_MINUTES = ((9 * 60 + 15, 11 * 60 + 35), (13 * 60, 15 * 60 + 5))
SETTLE_AFTER = (15, 5)
ENGINE_INTERVAL = 5.0
AUTO_INTERVAL = 60.0


def _cn_now() -> datetime:
    return datetime.now(_CN_TZ)


def _state_path(data_dir: Path) -> Path:
    p = Path(data_dir) / "paper"
    p.mkdir(parents=True, exist_ok=True)
    return p / "engine_state.json"


def _load_state(data_dir: Path) -> dict:
    p = _state_path(data_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(data_dir: Path, state: dict) -> None:
    paper.atomic_write_text(_state_path(data_dir), json.dumps(state, ensure_ascii=False, indent=2))


def is_trading_session(now: Optional[datetime] = None) -> bool:
    """CN 盘中判定：交易日 + 09:15~11:35 / 13:00~15:05（含集合竞价与尾盘缓冲）。"""
    now = now or _cn_now()
    if now.weekday() >= 5:
        return False
    try:
        from src.core import trading_calendar

        check = getattr(trading_calendar, "is_cn_trading_day", None)
        if check is None:
            check = lambda d: trading_calendar.is_market_open("cn", d)  # noqa: E731
        if not check(now.date()):
            return False
    except Exception:  # noqa: BLE001 - 日历不可用时仅按周末粗判
        pass
    t = now.hour * 60 + now.minute
    return any(start <= t <= end for start, end in _TRADING_MINUTES)


def live_prices(codes: List[str]) -> Dict[str, float]:
    """盘中价格：监控快照优先，缺失用数据源单只补取（失败静默跳过）。"""
    wanted = {paper.normalize_symbol(c) for c in codes if c}
    if not wanted:
        return {}
    out: Dict[str, float] = {}
    try:
        from src.services import realtime_monitor_service as monitor

        snap = monitor.get_monitor().snapshot()
        for code, q in snap.items():
            if code not in wanted:
                continue
            price = float(getattr(q, "price", 0) or 0)
            if price > 0:
                out[code] = price
    except Exception as exc:  # noqa: BLE001
        logger.debug("paper: monitor snapshot unavailable: %s", exc)
    missing = wanted - set(out)
    if missing:
        try:
            from data_provider.base import DataFetcherManager

            manager = DataFetcherManager()
            for code in missing:
                try:
                    quote = manager.get_realtime_quote(code, log_final_failure=False)
                except Exception:  # noqa: BLE001
                    continue
                price = float(getattr(quote, "price", 0) or 0) if quote is not None else 0.0
                if price > 0:
                    out[code] = price
        except Exception as exc:  # noqa: BLE001
            logger.debug("paper: quote fallback unavailable: %s", exc)
    return out


def _accounts() -> List[str]:
    data_dir = paper.default_data_dir()
    return paper.list_account_ids(data_dir)


def _collect_alert_events(data_dir: Path, state: dict) -> List[dict]:
    watermark = int(state.get("alert_watermark") or 0)
    events: List[dict] = []
    try:
        from sqlalchemy import select

        from src.storage import AlertTriggerRecord, DatabaseManager

        with DatabaseManager().get_session() as session:
            rows = (
                session.execute(
                    select(AlertTriggerRecord).where(AlertTriggerRecord.id > watermark).order_by(AlertTriggerRecord.id)
                )
                .scalars()
                .all()
            )
            max_id = watermark
            for row in rows:
                max_id = max(max_id, int(row.id))
                symbol = paper.normalize_symbol(str(row.target or ""))
                if not symbol or len(symbol) != 6:
                    continue
                day = row.triggered_at.date().isoformat() if row.triggered_at else paper.cn_today().isoformat()
                events.append(
                    {
                        "kind": "rule",
                        "match_id": int(row.rule_id or 0),
                        "symbol": symbol,
                        "side": "buy",
                        "date": day,
                        "price": row.observed_value,
                        "source": "alert_trigger",
                    }
                )
            state["alert_watermark"] = max_id
    except Exception as exc:  # noqa: BLE001
        logger.debug("paper: alert trigger poll failed: %s", exc)
    return events


def _collect_screening_events(data_dir: Path, state: dict) -> List[dict]:
    """选股新入选事件：每个策略取最近一次 run，与 seen 集差集 → 次日开盘买入。"""
    events: List[dict] = []
    try:
        from sqlalchemy import select

        from src.storage import DatabaseManager, ScreeningRun

        seen = state.setdefault("screening_seen", {})
        with DatabaseManager().get_session() as session:
            rows = (
                session.execute(select(ScreeningRun).order_by(ScreeningRun.id.desc()).limit(20)).scalars().all()
            )
        latest_by_strategy: Dict[str, ScreeningRun] = {}
        for run in rows:
            latest_by_strategy.setdefault(str(run.strategy), run)
        for strategy, run in latest_by_strategy.items():
            if run.market != "cn":
                continue
            seen_ids = set(seen.get(strategy, []))
            if run.run_id in seen_ids:
                continue
            try:
                payload = json.loads(run.result_json or "{}")
            except Exception:  # noqa: BLE001
                payload = {}
            candidates = payload.get("candidates") or payload.get("items") or []
            symbols = []
            for item in candidates if isinstance(candidates, list) else []:
                code = item.get("code") if isinstance(item, dict) else item
                sym = paper.normalize_symbol(str(code or ""))
                if len(sym) == 6:
                    symbols.append(sym)
            day = run.created_at.date().isoformat() if run.created_at else paper.cn_today().isoformat()
            for sym in symbols:
                events.append(
                    {
                        "kind": "strategy",
                        "match_id": strategy,
                        "symbol": sym,
                        "side": "buy",
                        "date": day,
                        "source": "screening_run",
                    }
                )
            seen[strategy] = list(set(seen_ids) | {run.run_id})[-20:]
    except Exception as exc:  # noqa: BLE001
        logger.debug("paper: screening poll failed: %s", exc)
    return events


class PaperEngine:
    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._status = {"running": False, "last_cycle_at": None, "last_fills": 0, "last_settle_date": None}

    # -- 生命周期 ----------------------------------------------------
    def start(self) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.status()
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._loop, name="paper-engine", daemon=True)
            self._status["running"] = True
            self._status.pop("reason", None)
            self._thread.start()
            logger.info("[paper engine] started")
            return self.status()

    def stop(self, timeout: float = 3.0) -> dict:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        self._status["running"] = False
        return self.status()

    def status(self) -> dict:
        data_dir = paper.default_data_dir()
        state = _load_state(data_dir)
        out = dict(self._status)
        out["session_active"] = is_trading_session()
        out["accounts"] = len(_accounts())
        out["last_settle_date"] = state.get("settled_date")
        out["now"] = _cn_now().isoformat(timespec="seconds")
        return out

    # -- 主循环 ------------------------------------------------------
    def _loop(self) -> None:
        auto_at = 0.0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.run_cycle()
                if time.monotonic() - auto_at >= AUTO_INTERVAL:
                    auto_at = time.monotonic()
                    self.run_auto()
                self.settle_if_due()
            except Exception as exc:  # noqa: BLE001 - 单轮异常不得终止引擎
                logger.warning("[paper engine] cycle failed: %s", exc)
            elapsed = time.monotonic() - started
            self._stop.wait(max(1.0, ENGINE_INTERVAL - elapsed))

    def run_cycle(self) -> int:
        """盘中撮合一轮：返回本轮的成交笔数。"""
        data_dir = paper.default_data_dir()
        accounts = _accounts()
        if not accounts:
            return 0
        if not is_trading_session():
            return 0
        codes: List[str] = []
        for aid in accounts:
            for o in paper.load_orders(data_dir, aid):
                if o["status"] == "pending" and o["order_type"] == "market":
                    codes.append(o["symbol"])
        if not codes:
            return 0
        prices = live_prices(codes)
        fills = 0
        for aid in accounts:
            fills += len(paper.evaluate_intraday(data_dir, prices, account_id=aid))
        self._status["last_cycle_at"] = _cn_now().isoformat(timespec="seconds")
        self._status["last_fills"] = fills
        if fills:
            logger.info("[paper engine] 本轮成交 %d 笔", fills)
        return fills

    def run_auto(self) -> dict:
        data_dir = paper.default_data_dir()
        state = _load_state(data_dir)
        events = _collect_alert_events(data_dir, state) + _collect_screening_events(data_dir, state)
        orders = 0
        for aid in _accounts():
            if events:
                orders += len(auto_rules.process_events(data_dir, events, account_id=aid))
        _save_state(data_dir, state)
        # auto_sell 巡检（用最新收盘/盘中价判断浮盈目标，仅挂单不下单）
        # load_positions() 返回 {symbol: {...}}，key 即标的代码，value 内不含 symbol 字段。
        prices = live_prices([sym for aid in _accounts() for sym in paper.load_positions(data_dir, aid).keys()])
        sells = 0
        if prices:
            for aid in _accounts():
                sells += len(auto_rules.auto_sell_sweep(data_dir, prices, account_id=aid))
        if orders or sells:
            logger.info("[paper engine] 自动跟单 %d 张 / 止盈 %d 张", orders, sells)
        return {"events": len(events), "orders": orders, "sells": sells}

    def settle_if_due(self, now: Optional[datetime] = None) -> Optional[dict]:
        now = now or _cn_now()
        if now.weekday() >= 5:
            return None
        data_dir = paper.default_data_dir()
        state = _load_state(data_dir)
        today = now.date().isoformat()
        if state.get("settled_date") == today:
            return None
        if (now.hour, now.minute) < SETTLE_AFTER:
            return None
        results = settle_all(data_dir, today)
        state["settled_date"] = today
        _save_state(data_dir, state)
        self._status["last_settle_date"] = today
        logger.info("[paper engine] 盘后结算完成 date=%s %s", today, results)
        return results


def settle_all(data_dir: Path, day: str) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for aid in paper.list_account_ids(data_dir):
        out[aid] = paper.settle_day(data_dir, day, account_id=aid)
    return out


_ENGINE: Optional[PaperEngine] = None


def get_engine() -> PaperEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = PaperEngine()
    return _ENGINE


def start_engine() -> dict:
    return get_engine().start()


def stop_engine() -> dict:
    return get_engine().stop()
