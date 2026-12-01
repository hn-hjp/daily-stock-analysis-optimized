# -*- coding: utf-8 -*-
"""Tests for retention pruning of append-only telemetry tables (P3-6)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta

import pytest

from src.config import Config
from src.services.retention_service import RetentionService
from src.storage import (
    AlertNotificationRecord,
    DataSourceHealth,
    DatabaseManager,
    LLMUsage,
)


@pytest.fixture()
def isolated_db(tmp_path):
    old_database_path = os.environ.get("DATABASE_PATH")
    db_path = tmp_path / "retention.db"
    os.environ["DATABASE_PATH"] = str(db_path)
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        if old_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = old_database_path


def _seed(db: DatabaseManager, now: datetime) -> None:
    old = now - timedelta(days=120)
    recent = now - timedelta(days=1)
    with db.session_scope() as session:
        session.add(DataSourceHealth(
            data_type="stock", provider="akshare", operation="daily",
            success=True, checked_at=old,
        ))
        session.add(DataSourceHealth(
            data_type="stock", provider="akshare", operation="daily",
            success=True, checked_at=recent,
        ))
        session.add(LLMUsage(
            call_type="analysis", model="test-model", called_at=old,
        ))
        session.add(LLMUsage(
            call_type="analysis", model="test-model", called_at=recent,
        ))
        session.add(AlertNotificationRecord(
            channel="web", success=True, created_at=old,
        ))
        session.add(AlertNotificationRecord(
            channel="web", success=True, created_at=recent,
        ))


def test_prune_removes_only_rows_past_retention(isolated_db: DatabaseManager) -> None:
    now = datetime(2024, 6, 30, 12, 0, 0)
    _seed(isolated_db, now)

    service = RetentionService(db_manager=isolated_db)
    removed = service.prune_expired(now=now)

    # health/alert 30d, usage 90d: the 120-day-old usage row is past 90d too.
    assert removed == {
        "data_source_health": 1,
        "llm_usage": 1,
        "alert_notifications": 1,
    }

    with isolated_db.session_scope() as session:
        assert session.query(DataSourceHealth).count() == 1
        assert session.query(LLMUsage).count() == 1
        assert session.query(AlertNotificationRecord).count() == 1


def test_zero_retention_disables_prune(isolated_db: DatabaseManager) -> None:
    now = datetime(2024, 6, 30, 12, 0, 0)
    _seed(isolated_db, now)

    service = RetentionService(
        db_manager=isolated_db,
        retention_days={"data_source_health": 0, "llm_usage": 0, "alert_notifications": 0},
    )
    removed = service.prune_expired(now=now)

    assert removed == {"data_source_health": 0, "llm_usage": 0, "alert_notifications": 0}
    with isolated_db.session_scope() as session:
        assert session.query(DataSourceHealth).count() == 2
        assert session.query(LLMUsage).count() == 2
        assert session.query(AlertNotificationRecord).count() == 2


def test_custom_retention_window(isolated_db: DatabaseManager) -> None:
    now = datetime(2024, 6, 30, 12, 0, 0)
    _seed(isolated_db, now)

    # Keep everything younger than 200 days -> nothing pruned.
    service = RetentionService(
        db_manager=isolated_db,
        retention_days={"data_source_health": 200, "llm_usage": 200, "alert_notifications": 200},
    )
    removed = service.prune_expired(now=now)

    assert sum(removed.values()) == 0
    with isolated_db.session_scope() as session:
        assert session.query(DataSourceHealth).count() == 2
