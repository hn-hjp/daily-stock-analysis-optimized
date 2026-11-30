# -*- coding: utf-8 -*-
"""P0: persistent provider health, recorded fail-open from run diagnostics.

This table is observational only. Nothing in the analysis or scoring path
reads it back, so a broken health write can never change a conclusion.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import case, func, select

from src.storage import Base, DataSourceHealth, DatabaseManager

logger = logging.getLogger(__name__)


class DataSourceHealthService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine, tables=[DataSourceHealth.__table__], checkfirst=True
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            logger.debug("[DataSourceHealth] cannot ensure table: %s", exc)

    def record_from_provider_run(self, run: Any) -> bool:
        """Persist one ``ProviderRun``. Returns True on success, never raises."""
        try:
            payload = run.to_dict() if hasattr(run, "to_dict") else dict(run)
            self.ensure_table()
            row = DataSourceHealth(
                trace_id=payload.get("trace_id"),
                data_type=str(payload.get("data_type") or "unknown")[:48],
                provider=str(payload.get("provider") or "unknown")[:64],
                operation=str(payload.get("operation") or "unknown")[:64],
                success=bool(payload.get("success")),
                latency_ms=payload.get("latency_ms"),
                record_count=payload.get("record_count"),
                error_type=str(payload.get("error_type") or "")[:64] or None,
                error_message=payload.get("error_message_sanitized")
                or payload.get("error_message"),
                fallback_from=payload.get("fallback_from"),
                fallback_to=payload.get("fallback_to"),
                cache_hit=payload.get("cache_hit"),
                stale_seconds=payload.get("stale_seconds"),
                details_json=json.dumps(
                    {
                        key: payload[key]
                        for key in (
                            "task_id",
                            "query_id",
                            "stock_code",
                            "trigger_source",
                            "scope",
                        )
                        if payload.get(key) is not None
                    },
                    ensure_ascii=False,
                ),
                checked_at=datetime.now(),
            )
            with self.db.session_scope() as session:
                session.add(row)
            return True
        except Exception as exc:  # noqa: BLE001 - fail-open by contract
            logger.debug("[DataSourceHealth] record failed: %s", exc)
            return False

    def recent(
        self,
        *,
        provider: Optional[str] = None,
        data_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        try:
            stmt = select(DataSourceHealth)
            if provider:
                stmt = stmt.where(DataSourceHealth.provider == provider)
            if data_type:
                stmt = stmt.where(DataSourceHealth.data_type == data_type)
            stmt = stmt.order_by(DataSourceHealth.id.desc()).limit(max(1, min(int(limit), 500)))
            with self.db.get_session() as session:
                rows = session.execute(stmt).scalars().all()
            return [row.to_dict() for row in rows]
        except Exception as exc:  # noqa: BLE001 - diagnostic endpoint stays up
            logger.debug("[DataSourceHealth] recent failed: %s", exc)
            return []

    def summary(self) -> List[Dict[str, Any]]:
        try:
            ok = case((DataSourceHealth.success.is_(True), 1), else_=0)
            stmt = (
                select(
                    DataSourceHealth.data_type,
                    DataSourceHealth.provider,
                    func.count(DataSourceHealth.id).label("total"),
                    func.sum(ok).label("ok"),
                    func.avg(DataSourceHealth.latency_ms).label("avg_latency_ms"),
                    func.max(DataSourceHealth.checked_at).label("last_checked_at"),
                )
                .group_by(DataSourceHealth.data_type, DataSourceHealth.provider)
                .order_by(DataSourceHealth.data_type, DataSourceHealth.provider)
            )
            with self.db.get_session() as session:
                rows = session.execute(stmt).all()
            return [
                {
                    "data_type": row[0],
                    "provider": row[1],
                    "total": int(row[2] or 0),
                    "ok": int(row[3] or 0),
                    "failed": int(row[2] or 0) - int(row[3] or 0),
                    "avg_latency_ms": round(float(row[4]), 2) if row[4] is not None else None,
                    "last_checked_at": row[5].isoformat() if row[5] else None,
                }
                for row in rows
            ]
        except Exception as exc:  # noqa: BLE001
            logger.debug("[DataSourceHealth] summary failed: %s", exc)
            return []
