# -*- coding: utf-8 -*-
"""P2: persist deterministic Market Light facts and expose them as evidence.

The snapshot is never an analysis input: no scoring, screening or trading path
reads this table. Backtest evidence only records the latest fact snapshot at or
before each analysis date, so a future snapshot can never leak backwards.
"""

from __future__ import annotations

import hashlib
import json
import logging
from bisect import bisect_right
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import select

from src.schemas.market_light import MarketLightSnapshot
from src.services.market_light_service import (
    build_current_snapshot,
    normalize_market_region,
)
from src.storage import (
    Base,
    DatabaseManager,
    MarketLightDailySnapshot,
    utc_naive_now,
)

logger = logging.getLogger(__name__)

SNAPSHOT_SOURCE = "market_light_deterministic_v1"
MAX_BACKTEST_DATES = 500


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()[:10]
    return date.fromisoformat(text)


class MarketLightSnapshotService:
    """Idempotent daily snapshot store for one deterministic market context."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine,
                tables=[MarketLightDailySnapshot.__table__],
                checkfirst=True,
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic store must stay fail-open
            logger.debug("[MarketLightSnapshot] cannot ensure table: %s", exc)

    def sync_current(self, region: str) -> Dict[str, Any]:
        """Build today's Market Light snapshot and store it once per session."""
        normalized_region = normalize_market_region(region)
        snapshot = MarketLightSnapshot.model_validate(build_current_snapshot(normalized_region)).model_dump()
        trade_date = _parse_date(snapshot.get("trade_date"))
        payload = _canonical(snapshot)
        self.ensure_table()

        action = "inserted"
        stored_payload: Dict[str, Any] = {}
        with self.db.session_scope() as session:
            row = session.execute(
                select(MarketLightDailySnapshot).where(
                    MarketLightDailySnapshot.region == normalized_region,
                    MarketLightDailySnapshot.trade_date == trade_date,
                    MarketLightDailySnapshot.source == SNAPSHOT_SOURCE,
                )
            ).scalar_one_or_none()
            if row is not None:
                if row.payload == payload:
                    action = "unchanged"
                else:
                    row.payload = payload
                    row.created_at = utc_naive_now()
                    action = "updated"
            else:
                session.add(
                    MarketLightDailySnapshot(
                        region=normalized_region,
                        trade_date=trade_date,
                        source=SNAPSHOT_SOURCE,
                        payload=payload,
                        created_at=utc_naive_now(),
                    )
                )
            session.flush()
            stored = row if row is not None else session.execute(
                select(MarketLightDailySnapshot).where(
                    MarketLightDailySnapshot.region == normalized_region,
                    MarketLightDailySnapshot.trade_date == trade_date,
                    MarketLightDailySnapshot.source == SNAPSHOT_SOURCE,
                )
            ).scalar_one()
            stored_payload = stored.to_dict()

        logger.info(
            "[MarketLightSnapshot] region=%s trade_date=%s action=%s score=%s status=%s",
            normalized_region,
            trade_date.isoformat(),
            action,
            snapshot.get("score"),
            snapshot.get("status"),
        )
        return {"action": action, "snapshot": stored_payload}

    def get(self, region: str, trade_date: Any) -> Optional[Dict[str, Any]]:
        normalized_region = normalize_market_region(region)
        parsed = _parse_date(trade_date)
        self.ensure_table()
        with self.db.get_session() as session:
            row = session.execute(
                select(MarketLightDailySnapshot).where(
                    MarketLightDailySnapshot.region == normalized_region,
                    MarketLightDailySnapshot.trade_date == parsed,
                    MarketLightDailySnapshot.source == SNAPSHOT_SOURCE,
                )
            ).scalar_one_or_none()
        return row.to_dict() if row is not None else None

    def list_snapshots(self, region: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        self.ensure_table()
        stmt = select(MarketLightDailySnapshot)
        if region:
            stmt = stmt.where(MarketLightDailySnapshot.region == normalize_market_region(region))
        stmt = stmt.order_by(
            MarketLightDailySnapshot.trade_date.desc(),
            MarketLightDailySnapshot.id.desc(),
        ).limit(max(1, min(int(limit), 500)))
        with self.db.get_session() as session:
            rows = session.execute(stmt).scalars().all()
        return [row.to_dict() for row in rows]

    def resolve_for_backtest(
        self,
        analysis_dates: Iterable[Any],
        *,
        region: str = "cn",
    ) -> Dict[str, Any]:
        """Attach only snapshots available at or before each analysis date."""
        normalized_region = normalize_market_region(region)
        requested: List[str] = []
        seen = set()
        for raw in analysis_dates or ():
            try:
                value = _parse_date(raw).isoformat()
            except (TypeError, ValueError):
                continue
            if value not in seen:
                seen.add(value)
                requested.append(value)
        requested.sort()
        truncated = len(requested) > MAX_BACKTEST_DATES
        requested = requested[:MAX_BACKTEST_DATES]

        result: Dict[str, Any] = {
            "status": "unavailable",
            "region": normalized_region,
            "source": SNAPSHOT_SOURCE,
            "requested_dates": requested,
            "covered_dates": 0,
            "truncated": truncated,
            "entries": [],
            "sha256": None,
        }
        if not requested:
            return result

        self.ensure_table()
        with self.db.get_session() as session:
            rows = session.execute(
                select(MarketLightDailySnapshot)
                .where(
                    MarketLightDailySnapshot.region == normalized_region,
                    MarketLightDailySnapshot.source == SNAPSHOT_SOURCE,
                    MarketLightDailySnapshot.trade_date <= date.fromisoformat(requested[-1]),
                )
                .order_by(MarketLightDailySnapshot.trade_date)
            ).scalars().all()
        available = [row for row in rows]
        available_dates = [row.trade_date for row in available]

        matched_payloads: List[Dict[str, Any]] = []
        for requested_date in requested:
            idx = bisect_right(available_dates, date.fromisoformat(requested_date)) - 1
            row = available[idx] if idx >= 0 else None
            snapshot = row.to_dict() if row is not None else None
            if snapshot is not None:
                result["covered_dates"] += 1
                matched_payloads.append(
                    {
                        "analysis_date": requested_date,
                        "trade_date": snapshot.get("trade_date"),
                        "status": (snapshot.get("payload") or {}).get("status"),
                        "score": (snapshot.get("payload") or {}).get("score"),
                    }
                )
            result["entries"].append(
                {
                    "analysis_date": requested_date,
                    "matched_trade_date": snapshot.get("trade_date") if snapshot else None,
                    "snapshot": snapshot,
                }
            )

        if result["covered_dates"] == len(requested):
            result["status"] = "available"
        elif result["covered_dates"] > 0:
            result["status"] = "partial"
        result["sha256"] = hashlib.sha256(
            _canonical(
                {
                    "region": normalized_region,
                    "source": SNAPSHOT_SOURCE,
                    "matches": matched_payloads,
                }
            ).encode("utf-8")
        ).hexdigest()
        return result
