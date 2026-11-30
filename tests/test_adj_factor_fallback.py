# -*- coding: utf-8 -*-
"""P1: AkShare hfq-factor fallback with provenance and fail-closed mixing."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.services import adj_factor_service as afs  # noqa: E402
from src.storage import AdjFactor, Base  # noqa: E402


class _FakeDB:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite://")
        Base.metadata.create_all(self._engine, tables=[AdjFactor.__table__])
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


def _fake_providers(monkeypatch) -> None:
    class FakePro:
        def adj_factor(self, **kwargs):
            raise RuntimeError("rate limit 1/hour")

    fake_ts = SimpleNamespace(
        set_token=lambda token: None,
        pro_api=lambda: FakePro(),
    )
    frame = pd.DataFrame(
        {
            "date": ["1900-01-01", "2025-12-19", "2026-01-06"],
            "hfq_factor": [1.0, 8.0, 9.0],
        }
    )
    fake_ak = SimpleNamespace(
        stock_zh_a_daily=lambda **kwargs: frame.copy(),
    )
    monkeypatch.setitem(sys.modules, "tushare", fake_ts)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    monkeypatch.setenv("TUSHARE_TOKEN", "test-token")


def _bars() -> list:
    return [
        SimpleNamespace(
            date=date(2026, 1, day),
            open=10.0,
            high=10.5,
            low=9.5,
            close=10.0,
        )
        for day in (5, 6, 7)
    ]


def test_akshare_fallback_forward_fills_and_records_source(monkeypatch) -> None:
    _fake_providers(monkeypatch)
    service = afs.AdjFactorService(_FakeDB())
    touched = service.sync_factors(
        "600519",
        date(2026, 1, 5),
        date(2026, 1, 7),
        target_dates=[bar.date for bar in _bars()],
    )
    assert touched == 3
    factors = service.load_factors("600519", date(2026, 1, 5), date(2026, 1, 7))
    assert factors == {
        date(2026, 1, 5): 8.0,
        date(2026, 1, 6): 9.0,
        date(2026, 1, 7): 9.0,
    }
    assert set(service.load_sources("600519", date(2026, 1, 5), date(2026, 1, 7)).values()) == {
        afs.AKSHARE_SOURCE
    }


def test_resolve_uses_fallback_and_reports_provenance(monkeypatch) -> None:
    _fake_providers(monkeypatch)
    service = afs.AdjFactorService(_FakeDB())
    result = service.resolve_for_bars(
        "600519", _bars(), source_adjustment="none"
    )
    assert result["ok"] is True
    assert result["factor_sources"] == [afs.AKSHARE_SOURCE]
    assert len(result["bars"]) == 3


def test_mixed_sources_fail_closed() -> None:
    db = _FakeDB()
    service = afs.AdjFactorService(db)
    with db.session_scope() as session:
        session.add(
            AdjFactor(
                code="600519",
                date=date(2026, 1, 5),
                factor=8.0,
                source=afs.TUSHARE_SOURCE,
            )
        )
        session.add(
            AdjFactor(
                code="600519",
                date=date(2026, 1, 6),
                factor=9.0,
                source=afs.AKSHARE_SOURCE,
            )
        )
    result = service.resolve_for_bars(
        "600519", _bars(), source_adjustment="none", auto_sync=False
    )
    assert result["ok"] is False
    assert result["unable_reason"] == "adj_factor_mixed_source"
