# -*- coding: utf-8 -*-
"""A4/P1: persist cumulative factors and resolve dynamic price basis.

Reads/writes only the additive ``adj_factor`` table. Tushare is preferred;
AkShare ``hfq-factor`` is a fallback source when Tushare is unavailable or
rate-limited. A factor is never invented: factor changes come from an explicit
provider row, and forward-fill only repeats the last *declared* change value.
Mixing sources inside one code/window fails closed.
"""
from __future__ import annotations

import logging
import math
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dotenv import dotenv_values
from sqlalchemy import select

from src.core.dynamic_price_basis import resolve_dynamic_prices, to_ts_code
from src.storage import AdjFactor, Base, DatabaseManager

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[2]

TUSHARE_SOURCE = "tushare:adj_factor"
AKSHARE_SOURCE = "akshare:hfq_factor"
LEGACY_SOURCE = "legacy:unknown"


def to_akshare_symbol(code: str) -> str:
    """Convert a plain A-share code to AkShare's ``sh600519`` style symbol."""
    digits = "".join(ch for ch in str(code or "").strip().upper() if ch.isdigit())
    if len(digits) != 6:
        raise ValueError(f"invalid A-share code: {code!r}")
    if digits[0] in ("6", "5", "9"):
        return f"sh{digits}"
    if digits[0] in ("0", "3", "2"):
        return f"sz{digits}"
    if digits[0] in ("4", "8"):
        return f"bj{digits}"
    raise ValueError(f"unsupported A-share code prefix: {code!r}")


def _valid_factor(value: Any) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


class AdjFactorService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine, tables=[AdjFactor.__table__], checkfirst=True
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            logger.warning("[AdjFactor] cannot ensure table: %s", exc)

    def load_factors(
        self, code: str, start: date, end: date
    ) -> Dict[date, float]:
        try:
            with self.db.get_session() as session:
                rows = session.execute(
                    select(AdjFactor.date, AdjFactor.factor).where(
                        AdjFactor.code == code,
                        AdjFactor.date >= start,
                        AdjFactor.date <= end,
                    )
                ).all()
            return {row[0]: float(row[1]) for row in rows}
        except Exception as exc:  # noqa: BLE001 - legacy DB without the table
            logger.debug("[AdjFactor] load failed for %s: %s", code, exc)
            return {}

    def load_sources(self, code: str, start: date, end: date) -> Dict[date, str]:
        try:
            with self.db.get_session() as session:
                rows = session.execute(
                    select(AdjFactor.date, AdjFactor.source).where(
                        AdjFactor.code == code,
                        AdjFactor.date >= start,
                        AdjFactor.date <= end,
                    )
                ).all()
            return {row[0]: str(row[1] or LEGACY_SOURCE) for row in rows}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[AdjFactor] source load failed for %s: %s", code, exc)
            return {}

    def latest_factor(self, code: str, on_or_before: date) -> Optional[float]:
        try:
            with self.db.get_session() as session:
                row = session.execute(
                    select(AdjFactor.factor)
                    .where(AdjFactor.code == code, AdjFactor.date <= on_or_before)
                    .order_by(AdjFactor.date.desc())
                    .limit(1)
                ).scalar_one_or_none()
            return float(row) if row is not None else None
        except Exception as exc:  # noqa: BLE001
            logger.debug("[AdjFactor] latest lookup failed for %s: %s", code, exc)
            return None

    def _upsert_rows(
        self, code: str, rows: Sequence[Tuple[date, float]], source: str
    ) -> int:
        existing_sources = self.load_sources(
            code, min((row[0] for row in rows), default=date.min),
            max((row[0] for row in rows), default=date.min),
        )
        if existing_sources and any(value != source for value in existing_sources.values()):
            logger.warning(
                "[AdjFactor] %s has mixed existing sources; refusing to append %s",
                code,
                source,
            )
            return 0
        touched = 0
        try:
            self.ensure_table()
            with self.db.session_scope() as session:
                for day, factor in rows:
                    current = session.execute(
                        select(AdjFactor).where(
                            AdjFactor.code == code, AdjFactor.date == day
                        )
                    ).scalar_one_or_none()
                    if current is None:
                        session.add(
                            AdjFactor(
                                code=code,
                                date=day,
                                factor=float(factor),
                                source=source,
                                fetched_at=datetime.now(),
                            )
                        )
                    else:
                        current.factor = float(factor)
                        current.source = source
                        current.fetched_at = datetime.now()
                    touched += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AdjFactor] upsert failed for %s: %s", code, exc)
            return 0
        return touched

    def _sync_from_tushare(
        self, code: str, start: date, end: date
    ) -> Optional[List[Tuple[date, float]]]:
        token = os.getenv("TUSHARE_TOKEN") or dotenv_values(
            APP_ROOT / ".env"
        ).get("TUSHARE_TOKEN")
        if not token:
            logger.warning("[AdjFactor] TUSHARE_TOKEN missing; trying fallback source")
            return None
        try:
            import tushare as ts

            ts.set_token(token)
            frame = ts.pro_api().adj_factor(
                ts_code=to_ts_code(code),
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
            )
        except Exception as exc:  # noqa: BLE001 - quota/network error
            logger.warning("[AdjFactor] Tushare fetch failed for %s: %s", code, exc)
            return None
        if frame is None or len(frame) == 0:
            return None
        rows: List[Tuple[date, float]] = []
        for item in frame.itertuples(index=False):
            raw_date = str(getattr(item, "trade_date", ""))[:8]
            if len(raw_date) != 8:
                continue
            try:
                day = date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:]))
            except ValueError:
                continue
            factor = getattr(item, "adj_factor", None)
            if start <= day <= end and _valid_factor(factor):
                rows.append((day, float(factor)))
        return rows or None

    def _sync_from_akshare(
        self,
        code: str,
        start: date,
        end: date,
        target_dates: Sequence[date],
    ) -> Optional[List[Tuple[date, float]]]:
        if not target_dates:
            logger.warning(
                "[AdjFactor] AkShare fallback needs explicit bar dates for %s", code
            )
            return None
        try:
            import akshare as ak

            frame = ak.stock_zh_a_daily(
                symbol=to_akshare_symbol(code),
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
                adjust="hfq-factor",
            )
        except Exception as exc:  # noqa: BLE001 - network/API failure
            logger.warning("[AdjFactor] AkShare fetch failed for %s: %s", code, exc)
            return None
        if frame is None or len(frame) == 0:
            return None
        changes: List[Tuple[date, float]] = []
        for item in frame.itertuples(index=False):
            raw_date = str(getattr(item, "date", ""))[:10]
            try:
                day = date.fromisoformat(raw_date)
            except ValueError:
                continue
            if day == date(1900, 1, 1):  # Sina sentinel, not a real factor change
                continue
            value = getattr(item, "hfq_factor", None)
            if _valid_factor(value):
                changes.append((day, float(value)))
        if not changes:
            return None
        changes.sort(key=lambda item: item[0])
        rows: List[Tuple[date, float]] = []
        for bar_date in sorted(set(target_dates)):
            if not start <= bar_date <= end:
                continue
            prior = [item for item in changes if item[0] <= bar_date]
            if not prior:
                continue
            rows.append((bar_date, prior[-1][1]))
        return rows or None

    def sync_factors(
        self,
        code: str,
        start: date,
        end: date,
        *,
        force: bool = False,
        target_dates: Optional[Sequence[date]] = None,
    ) -> int:
        """Fetch factors from Tushare, then AkShare; upsert one source only."""
        if start > end:
            return 0
        needed = len(set(target_dates)) if target_dates else (end - start).days + 1
        existing = self.load_factors(code, start, end)
        if not force and len(existing) >= min(needed, 40):
            return 0

        rows = self._sync_from_tushare(code, start, end)
        source = TUSHARE_SOURCE
        if rows is None:
            rows = self._sync_from_akshare(code, start, end, list(target_dates or []))
            source = AKSHARE_SOURCE
        if rows is None:
            logger.warning("[AdjFactor] no factor source available for %s", code)
            return 0
        return self._upsert_rows(code, rows, source)

    def resolve_for_bars(
        self,
        code: str,
        bars: Sequence[Any],
        *,
        source_adjustment: Optional[str],
        auto_sync: bool = True,
    ) -> Dict[str, Any]:
        """Resolve dynamic prices, fetching missing factors at most once."""
        if not bars:
            return {
                "ok": False,
                "unable_reason": "adj_factor_missing",
                "price_basis": "dynamic",
                "bars": [],
            }
        start = min(bar.date for bar in bars)
        end = max(bar.date for bar in bars)
        target_dates = [bar.date for bar in bars]
        sources = self.load_sources(code, start, end)
        if len(set(sources.values())) > 1:
            return {
                "ok": False,
                "unable_reason": "adj_factor_mixed_source",
                "price_basis": "dynamic",
                "bars": [],
            }
        factors = self.load_factors(code, start, end)
        if auto_sync and any(bar_date not in factors for bar_date in target_dates):
            self.sync_factors(code, start, end, target_dates=target_dates)
            sources = self.load_sources(code, start, end)
            factors = self.load_factors(code, start, end)
        if len(set(sources.values())) > 1:
            return {
                "ok": False,
                "unable_reason": "adj_factor_mixed_source",
                "price_basis": "dynamic",
                "bars": [],
            }
        reference = self.latest_factor(code, end) or (
            max(factors.values()) if factors else None
        )
        resolved = resolve_dynamic_prices(
            bars,
            factors,
            source_adjustment=source_adjustment,
            latest_factor=reference,
        )
        if resolved.get("ok"):
            resolved["factor_sources"] = sorted(set(sources.values()))
        return resolved
