# -*- coding: utf-8 -*-
"""Retention pruning for append-only observational / telemetry tables (P3-6).

The following tables are additive audit logs and are never read back by the
analysis or scoring path, so they can grow without bound unless pruned:

- ``data_source_health``  (``checked_at``)  provider attempt health log
- ``llm_usage``           (``called_at``)   per-call token usage audit log
- ``alert_notifications`` (``created_at``)   alert notification attempt log

Rows older than the configured retention window are removed on a schedule.
Defaults are conservative; per-table day counts can be overridden. A zero or
negative retention value disables pruning for that table.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from sqlalchemy import delete

from src.storage import (
    AlertNotificationRecord,
    DataSourceHealth,
    DatabaseManager,
    LLMUsage,
)

logger = logging.getLogger(__name__)

# Default retention window in days per table.
DEFAULT_RETENTION_DAYS: Dict[str, int] = {
    "data_source_health": 30,
    "llm_usage": 90,
    "alert_notifications": 30,
}

# table name -> (ORM model, timestamp column name)
_TABLES: Dict[str, Tuple[type, str]] = {
    "data_source_health": (DataSourceHealth, "checked_at"),
    "llm_usage": (LLMUsage, "called_at"),
    "alert_notifications": (AlertNotificationRecord, "created_at"),
}


class RetentionService:
    """Prune expired rows from append-only telemetry tables."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        retention_days: Optional[Dict[str, int]] = None,
    ) -> None:
        self.db = db_manager or DatabaseManager.get_instance()
        self._retention: Dict[str, int] = {**DEFAULT_RETENTION_DAYS, **(retention_days or {})}

    def retention_days(self, table: str) -> Optional[int]:
        """Return the configured retention days for a table (None if unknown)."""
        return self._retention.get(table)

    def prune_expired(self, *, now: Optional[datetime] = None) -> Dict[str, int]:
        """Delete rows older than each table's retention window.

        Returns a mapping of table name -> number of removed rows. A failed
        per-table prune is logged and reported as 0, never raised.
        """
        now = now or datetime.now()
        removed: Dict[str, int] = {}

        with self.db.get_session() as session:
            for name, (model, col_name) in _TABLES.items():
                days = self._retention.get(name)
                if not days or days <= 0:
                    removed[name] = 0
                    continue

                cutoff = now - timedelta(days=days)
                column = getattr(model, col_name)
                try:
                    result = session.execute(delete(model).where(column < cutoff))
                    removed[name] = int(result.rowcount or 0)
                except Exception as exc:  # noqa: BLE001 - telemetry only, fail-open
                    logger.warning("[Retention] prune %s failed: %s", name, exc)
                    removed[name] = 0

            session.commit()

        total = sum(removed.values())
        if total:
            logger.info("[Retention] pruned %d expired row(s): %s", total, removed)
        return removed
