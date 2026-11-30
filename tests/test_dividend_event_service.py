# -*- coding: utf-8 -*-
"""P1: dividend candidates are persisted with provenance and never applied."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.services import dividend_event_service as des  # noqa: E402
from src.storage import Base, DividendEvent  # noqa: E402


class _FakeDB:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite://")
        Base.metadata.create_all(self._engine, tables=[DividendEvent.__table__])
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


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "end_date": ["20251231"],
            "ann_date": ["20260401"],
            "div_proc": ["实施"],
            "ex_date": ["20260626"],
            "record_date": ["20260625"],
            "pay_date": ["20260626"],
            "cash_div_tax": [8.88],
            "stk_div": [0.0],
        }
    )


def test_sync_parses_and_is_idempotent(monkeypatch) -> None:
    class FakePro:
        def dividend(self, **kwargs):
            assert kwargs.get("ts_code") == "600519.SH"
            return _frame()

    fake_ts = SimpleNamespace(
        set_token=lambda token: None,
        pro_api=lambda: FakePro(),
    )
    monkeypatch.setitem(sys.modules, "tushare", fake_ts)
    monkeypatch.setenv("TUSHARE_TOKEN", "test-token")
    db = _FakeDB()
    service = des.DividendEventService(db)
    assert service.sync("600519") == 1
    assert service.sync("600519") == 1  # upsert, not duplicate
    items = service.list_events(code="600519")
    assert len(items) == 1
    assert items[0]["ex_date"] == "2026-06-26"
    assert items[0]["cash_dividend_per_share"] == 8.88
    assert items[0]["source"] == des.SOURCE
    assert items[0]["source_batch_id"] == des.BATCH_ID


def test_provider_failure_returns_zero(monkeypatch) -> None:
    class FakePro:
        def dividend(self, **kwargs):
            raise RuntimeError("no permission")

    fake_ts = SimpleNamespace(
        set_token=lambda token: None,
        pro_api=lambda: FakePro(),
    )
    monkeypatch.setitem(sys.modules, "tushare", fake_ts)
    monkeypatch.setenv("TUSHARE_TOKEN", "test-token")
    service = des.DividendEventService(_FakeDB())
    assert service.sync("600519") == 0
