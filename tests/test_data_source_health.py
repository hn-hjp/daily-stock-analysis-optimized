# -*- coding: utf-8 -*-
"""P0: provider health is persisted, queryable, and strictly fail-open."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.services import run_diagnostics as rd  # noqa: E402
from src.services.data_source_health_service import DataSourceHealthService  # noqa: E402
from src.storage import Base, DataSourceHealth  # noqa: E402


class _FakeDB:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite://")
        Base.metadata.create_all(self._engine, tables=[DataSourceHealth.__table__])
        self._session = sessionmaker(bind=self._engine)

    def get_session(self):
        return self._session()

    @contextmanager
    def session_scope(self):
        session = self._session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _run(success: bool, **kwargs):
    return rd.ProviderRun(
        trace_id="trace-1",
        data_type="daily_data",
        provider="TushareFetcher",
        operation="get_daily_data",
        success=success,
        **kwargs,
    )


def test_record_recent_and_summary() -> None:
    service = DataSourceHealthService(_FakeDB())
    assert service.record_from_provider_run(
        _run(True, latency_ms=120, record_count=321)
    )
    assert service.record_from_provider_run(
        _run(
            False,
            latency_ms=900,
            error_type="DataFetchError",
            error_message_sanitized="timeout",
        )
    )
    recent = service.recent()
    assert len(recent) == 2
    assert recent[-1]["provider"] == "TushareFetcher"
    summary = service.summary()
    assert len(summary) == 1
    assert summary[0]["total"] == 2
    assert summary[0]["ok"] == 1
    assert summary[0]["failed"] == 1
    assert summary[0]["avg_latency_ms"] == 510.0


def test_global_sink_never_breaks_provider_diagnostics(monkeypatch) -> None:
    class BrokenSink:
        def record_from_provider_run(self, run) -> None:
            raise RuntimeError("db down")

    monkeypatch.setattr(rd, "_HEALTH_SINK", BrokenSink())
    token = rd.activate_run_diagnostic_context(trace_id="trace-fail-open")
    try:
        rd.record_provider_run(
            data_type="daily_data",
            provider="TushareFetcher",
            operation="get_daily_data",
            success=True,
        )
    finally:
        rd.reset_run_diagnostic_context(token)
    context = rd.get_current_diagnostic_context()
    assert context is None
