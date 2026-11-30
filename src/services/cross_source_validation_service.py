# -*- coding: utf-8 -*-
"""P2: 同口径跨源抽样校验（报告 16.4 第三项，此前唯一未做的 P2 行项）。

为什么扶摇能补上这一项
----------------------
报告 16.4 写明「跨源抽样校验（同口径 Tushare/Akshare/腾讯）」的前置风险是
「不同复权口径不可直接比价，先归一」。生产库里 AkShare/腾讯/Efinance 是
``forward``、Tushare 是 ``none``，直接比价会得出虚假差异。扶摇日线锁定
``adjust=none``（服务端默认 forward，官方前复权序列有逐日漂移，禁止使用），
与 P1 重建后的单一不复权口径完全同口径，因此它是第一个**无需归一即可比价**
的独立商业源。

铁律
----
- 只比本地 ``price_adjustment == 'none'`` 的 bar；出现 forward/backward/unknown
  即整体 ``skipped_adjustment_mismatch``，不归一、不猜测、不强行比价。
- 差异超阈值记 ``divergent`` 并 fail-closed：**不改写 stock_daily 任何价格**，
  不参与评分、选股、撮合或回测；结果只作为可查询的事实证据。
- 未配置 FUYAO_API_KEY 时返回 ``unavailable``，不发网络请求、不写表、不伪造。
"""
from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select

from src.config import get_config
from src.core.price_adjustment import NONE, normalize_adjustment
from src.storage import (
    Base,
    CrossSourceCheck,
    DatabaseManager,
    StockDaily,
    utc_naive_now,
)

logger = logging.getLogger(__name__)

REFERENCE_SOURCE = "fuyao:raw_daily_k(adjust=none)"


def normalize_check_code(code: str) -> str:
    """轻量规范化为六位 A 股代码，避免为此导入重量级 data_provider.base。"""
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(digits) != 6:
        raise ValueError(f"invalid A-share code: {code!r}")
    return digits


class CrossSourceValidationService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None, config=None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.config = config or get_config()

    # ---- 配置状态（不泄露 Key，不自动发起网络探测） ----
    def status(self) -> Dict[str, Any]:
        key = (getattr(self.config, "fuyao_api_key", None) or "").strip()
        return {
            "configured": bool(key),
            "available": bool(key),
            "enabled_in_daily_chain": bool(
                getattr(self.config, "fuyao_enabled", False)
            ),
            "cross_check_enabled": bool(
                getattr(self.config, "fuyao_cross_check_enabled", True)
            ),
            "threshold_pct": float(
                getattr(self.config, "fuyao_cross_check_threshold_pct", 0.5)
            ),
            "reference_source": REFERENCE_SOURCE,
            "reference_price_adjustment": NONE,
            "base_url": getattr(self.config, "fuyao_base_url", ""),
            "policy": "compare_only_never_rewrite",
        }

    def _build_fetcher(self):
        from data_provider.fuyao_fetcher import FuyaoFetcher

        key = (getattr(self.config, "fuyao_api_key", None) or "").strip()
        if not key:
            return None
        return FuyaoFetcher(
            api_key=key,
            base_url=getattr(self.config, "fuyao_base_url", "https://fuyao.aicubes.cn"),
            timeout=float(getattr(self.config, "fuyao_timeout_seconds", 20.0)),
            priority=int(getattr(self.config, "fuyao_priority", 90)),
        )

    def probe(self) -> Dict[str, Any]:
        """显式 Key 实探（先探后存），默认端点不调用以免消耗配额。"""
        fetcher = self._build_fetcher()
        if fetcher is None:
            return {"configured": False, "ok": False, "detail": "缺少 FUYAO_API_KEY"}
        try:
            ok, detail = fetcher.probe()
            return {"configured": True, "ok": bool(ok), "detail": detail}
        finally:
            fetcher.close()

    # ---- 主流程 ----
    def run(
        self,
        code: str,
        dates: Optional[Sequence[str]] = None,
        limit: int = 5,
        *,
        probe_key: bool = False,
    ) -> Dict[str, Any]:
        normalized = normalize_check_code(code)
        threshold = float(
            getattr(self.config, "fuyao_cross_check_threshold_pct", 0.5)
        )
        base = {
            "code": normalized,
            "reference_source": REFERENCE_SOURCE,
            "threshold_pct": threshold,
            "local_price_adjustment_required": NONE,
        }

        fetcher = self._build_fetcher()
        if fetcher is None:
            return {
                **base,
                "status": "unavailable",
                "reason": "FUYAO_API_KEY 未配置；未发起网络请求、未写入任何数据",
                "items": [],
            }
        if not bool(getattr(self.config, "fuyao_cross_check_enabled", True)):
            fetcher.close()
            return {
                **base,
                "status": "disabled",
                "reason": "FUYAO_CROSS_CHECK_ENABLED=false",
                "items": [],
            }

        if probe_key:
            ok, detail = fetcher.probe()
            if not ok:
                fetcher.close()
                return {
                    **base,
                    "status": "key_invalid",
                    "reason": f"扶摇 Key 实探失败: {detail}",
                    "items": [],
                }

        try:
            parsed_dates = _parse_dates(dates)
            local_bars = self._load_local_bars(normalized, parsed_dates, limit)
            if not local_bars:
                return {
                    **base,
                    "status": "no_local_bars",
                    "reason": "本地 stock_daily 无该代码的可比 bar",
                    "items": [],
                }

            # 口径门禁：只接受全部为 none 的窗口，不做任何复权归一
            adjustments = sorted(
                {
                    normalize_adjustment(getattr(bar, "price_adjustment", None))
                    for bar in local_bars
                }
            )
            if adjustments != [NONE]:
                return {
                    **base,
                    "status": "skipped_adjustment_mismatch",
                    "reason": (
                        "本地窗口复权口径不是单一 none，按报告 16.4 前置条件"
                        "跳过比对（不归一、不猜测）"
                    ),
                    "local_adjustments": adjustments,
                    "local_bar_count": len(local_bars),
                    "items": [],
                }

            start_day = min(bar.date for bar in local_bars)
            end_day = max(bar.date for bar in local_bars)
            request_start = time.time()
            try:
                reference_bars = fetcher.get_raw_bars(
                    normalized, start_day.isoformat(), end_day.isoformat()
                )
                self._record_provider_run(
                    success=True,
                    latency_ms=int((time.time() - request_start) * 1000),
                    record_count=len(reference_bars),
                )
            except Exception as exc:  # noqa: BLE001 - network/provider failure
                self._record_provider_run(
                    success=False,
                    latency_ms=int((time.time() - request_start) * 1000),
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                return {
                    **base,
                    "status": "reference_unavailable",
                    "reason": f"扶摇原始日线获取失败: {exc}",
                    "items": [],
                }

            by_date = {bar["date"]: bar for bar in reference_bars}
            run_id = hashlib.sha256(
                f"{normalized}|{utc_naive_now().isoformat()}|{uuid.uuid4().hex}".encode()
            ).hexdigest()[:16]
            items: List[Dict[str, Any]] = []
            for bar in sorted(local_bars, key=lambda item: item.date):
                item = self._compare_one(
                    normalized, bar, by_date.get(bar.date), threshold, run_id
                )
                items.append(item)

            divergent = sum(1 for item in items if item["status"] == "divergent")
            missing = sum(1 for item in items if item["status"] == "missing_reference")
            if divergent:
                overall = "divergent"
            elif missing:
                overall = "partial"
            else:
                overall = "ok"
            return {
                **base,
                "status": overall,
                "fail_closed": divergent > 0,
                "run_id": run_id,
                "checked": len(items),
                "divergent": divergent,
                "missing_reference": missing,
                "window": [start_day.isoformat(), end_day.isoformat()],
                "items": items,
            }
        finally:
            fetcher.close()

    def _compare_one(
        self,
        code: str,
        bar: Any,
        reference: Optional[Dict[str, Any]],
        threshold: float,
        run_id: str,
    ) -> Dict[str, Any]:
        local_close = _safe_float(getattr(bar, "close", None))
        if reference is None or local_close is None or local_close <= 0:
            status = "missing_reference"
            reason = "扶摇无该交易日原始收盘价，或本地收盘价不可用"
            deviation = None
            reference_close = None
        else:
            reference_close = float(reference["close"])
            deviation = abs(reference_close - local_close) / local_close * 100.0
            if deviation > threshold:
                status = "divergent"
                reason = (
                    f"同口径收盘价偏差 {deviation:.4f}% 超过阈值 {threshold:.4f}%；"
                    "已 fail-closed，未改写任何价格"
                )
            else:
                status = "ok"
                reason = None

        self._upsert(
            code=code,
            trade_date=bar.date,
            local_adjustment=str(getattr(bar, "price_adjustment", None) or NONE),
            local_close=local_close,
            reference_close=reference_close,
            deviation_pct=deviation,
            threshold_pct=threshold,
            status=status,
            reason=reason,
            run_id=run_id,
        )
        return {
            "trade_date": bar.date.isoformat(),
            "local_adjustment": getattr(bar, "price_adjustment", None),
            "local_close": local_close,
            "reference_close": reference_close,
            "deviation_pct": deviation,
            "status": status,
            "reason": reason,
        }

    def _load_local_bars(
        self, code: str, dates: Optional[List[date]], limit: int
    ) -> List[Any]:
        self.ensure_table()
        with self.db.get_session() as session:
            query = select(StockDaily).where(StockDaily.code == code)
            if dates:
                query = query.where(StockDaily.date.in_(dates))
            else:
                query = query.order_by(StockDaily.date.desc()).limit(max(1, min(limit, 60)))
            rows = session.execute(query).scalars().all()
        return list(rows)

    def _upsert(self, **kwargs: Any) -> None:
        try:
            self.ensure_table()
            with self.db.session_scope() as session:
                current = session.execute(
                    select(CrossSourceCheck).where(
                        CrossSourceCheck.code == kwargs["code"],
                        CrossSourceCheck.trade_date == kwargs["trade_date"],
                        CrossSourceCheck.reference_source == REFERENCE_SOURCE,
                    )
                ).scalar_one_or_none()
                if current is None:
                    session.add(
                        CrossSourceCheck(
                            reference_source=REFERENCE_SOURCE,
                            **kwargs,
                        )
                    )
                else:
                    for key, value in kwargs.items():
                        setattr(current, key, value)
                    current.created_at = utc_naive_now()
        except Exception as exc:  # noqa: BLE001 - diagnostic store stays fail-open
            logger.warning("[CrossSourceCheck] upsert failed: %s", exc)

    def list_checks(
        self, code: Optional[str] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        try:
            self.ensure_table()
            with self.db.get_session() as session:
                query = select(CrossSourceCheck)
                if code:
                    query = query.where(
                        CrossSourceCheck.code == normalize_check_code(code)
                    )
                rows = session.execute(
                    query.order_by(CrossSourceCheck.created_at.desc()).limit(
                        max(1, min(limit, 500))
                    )
                ).scalars().all()
            return [row.to_dict() for row in rows]
        except Exception as exc:  # noqa: BLE001
            logger.warning("[CrossSourceCheck] list failed: %s", exc)
            return []

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine,
                tables=[CrossSourceCheck.__table__],
                checkfirst=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[CrossSourceCheck] cannot ensure table: %s", exc)

    @staticmethod
    def _record_provider_run(
        *,
        success: bool,
        latency_ms: int,
        record_count: int = 0,
        error_type: str = "",
        error_message: str = "",
    ) -> None:
        try:
            from src.services.run_diagnostics import record_provider_run

            record_provider_run(
                data_type="daily_data",
                provider="FuyaoFetcher",
                operation="cross_source_check",
                success=success,
                latency_ms=latency_ms,
                record_count=record_count,
                error_type=error_type,
                error_message=error_message,
            )
        except Exception as exc:  # noqa: BLE001 - diagnostics must not break the check
            logger.debug("[CrossSourceCheck] provider run not recorded: %s", exc)


def _parse_dates(dates: Optional[Sequence[str]]) -> Optional[List[date]]:
    if not dates:
        return None
    return [date.fromisoformat(str(value).strip()[:10]) for value in dates]


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
