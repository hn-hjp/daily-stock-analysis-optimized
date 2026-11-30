# -*- coding: utf-8 -*-
"""P1: candidate dividend/split facts from Tushare ``dividend``.

Additive, observational table only. These events are never applied to
portfolio P&L, order fills, or backtest returns by this service.
"""
from __future__ import annotations

import logging
import math
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import dotenv_values
from sqlalchemy import select

from src.core.dynamic_price_basis import to_ts_code
from src.storage import Base, DatabaseManager, DividendEvent

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[2]
SOURCE = "tushare:dividend"
BATCH_ID = "tushare-dividend-v1"


def _parse_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    if not text or text.lower() in ("none", "nan", "nat"):
        return None
    compact = text[:10].replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        return None
    try:
        return date(int(compact[:4]), int(compact[4:6]), int(compact[6:]))
    except ValueError:
        return None


def _safe_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _plain_code(value: Any) -> Optional[str]:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits[:6] if len(digits) >= 6 else None


class DividendEventService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine, tables=[DividendEvent.__table__], checkfirst=True
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            logger.debug("[DividendEvent] cannot ensure table: %s", exc)

    def _fetch_frame(
        self,
        code: Optional[str],
        start_date: Optional[date],
        end_date: Optional[date],
    ):
        token = os.getenv("TUSHARE_TOKEN") or dotenv_values(
            APP_ROOT / ".env"
        ).get("TUSHARE_TOKEN")
        if not token:
            logger.warning("[DividendEvent] TUSHARE_TOKEN missing")
            return None
        params: Dict[str, str] = {}
        if code:
            try:
                params["ts_code"] = to_ts_code(code)
            except ValueError as exc:
                logger.warning("[DividendEvent] skip unsupported code %s: %s", code, exc)
                return None
        if start_date:
            params["start_date"] = start_date.strftime("%Y%m%d")
        if end_date:
            params["end_date"] = end_date.strftime("%Y%m%d")
        try:
            import tushare as ts

            ts.set_token(token)
            return ts.pro_api().dividend(**params)
        except Exception as exc:  # noqa: BLE001 - provider failure is a refusal
            logger.warning("[DividendEvent] Tushare fetch failed for %s: %s", code or "all", exc)
            return None

    def _upsert_frame(self, frame, code_override: Optional[str]) -> int:
        if frame is None or len(frame) == 0:
            return 0
        touched = 0
        try:
            self.ensure_table()
            with self.db.session_scope() as session:
                for item in frame.itertuples(index=False):
                    code = code_override or _plain_code(getattr(item, "ts_code", None))
                    if not code:
                        continue
                    end = _parse_date(getattr(item, "end_date", None))
                    ann = _parse_date(getattr(item, "ann_date", None))
                    proc = str(getattr(item, "div_proc", "") or "")[:32] or None
                    current = session.execute(
                        select(DividendEvent).where(
                            DividendEvent.code == code,
                            DividendEvent.end_date.is_(end) if end is None else DividendEvent.end_date == end,
                            DividendEvent.ann_date.is_(ann) if ann is None else DividendEvent.ann_date == ann,
                            DividendEvent.div_proc.is_(proc) if proc is None else DividendEvent.div_proc == proc,
                        )
                    ).scalar_one_or_none()
                    if current is None:
                        current = DividendEvent(
                            code=code,
                            end_date=end,
                            ann_date=ann,
                            div_proc=proc,
                            source=SOURCE,
                            source_batch_id=BATCH_ID,
                        )
                        session.add(current)
                    current.ex_date = _parse_date(getattr(item, "ex_date", None))
                    current.record_date = _parse_date(getattr(item, "record_date", None))
                    current.pay_date = _parse_date(getattr(item, "pay_date", None))
                    current.cash_dividend_per_share = _safe_float(
                        getattr(item, "cash_div_tax", None)
                    )
                    current.stock_dividend_per_share = _safe_float(
                        getattr(item, "stk_div", None)
                    )
                    current.source = SOURCE
                    current.source_batch_id = BATCH_ID
                    touched += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DividendEvent] upsert failed: %s", exc)
            return 0
        return touched

    def sync(
        self,
        code: Optional[str] = None,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> int:
        """Fetch dividend candidates and upsert. ``None`` code means all codes."""
        frame = self._fetch_frame(code, start_date, end_date)
        return self._upsert_frame(frame, code)

    def list_events(
        self, *, code: Optional[str] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        try:
            stmt = select(DividendEvent)
            if code:
                stmt = stmt.where(DividendEvent.code == code)
            stmt = stmt.order_by(
                DividendEvent.ex_date.desc(), DividendEvent.id.desc()
            ).limit(max(1, min(int(limit), 500)))
            with self.db.get_session() as session:
                rows = session.execute(stmt).scalars().all()
            return [row.to_dict() for row in rows]
        except Exception as exc:  # noqa: BLE001 - diagnostic endpoint stays up
            logger.debug("[DividendEvent] read failed: %s", exc)
            return []
