# -*- coding: utf-8 -*-
"""P2: same-basis cross-source sampling check (report 16.4 third item).

All provider calls are stubbed: no network, no quota, no write to stock_daily.
"""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.services.cross_source_validation_service import (  # noqa: E402
    CrossSourceValidationService,
)
from src.storage import Base, CrossSourceCheck, StockDaily  # noqa: E402

DATES = [date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27)]
CLOSES = {DATES[0]: 100.0, DATES[1]: 101.0, DATES[2]: 102.0}


class _FakeDB:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite://")
        Base.metadata.create_all(
            self._engine,
            tables=[StockDaily.__table__, CrossSourceCheck.__table__],
        )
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


class _StubFetcher:
    def __init__(self, bars=None, *, probe_ok=True, error=None):
        self.bars = bars or []
        self.probe_ok = probe_ok
        self.error = error
        self.closed = False
        self.raw_calls = []

    def probe(self):
        return self.probe_ok, "ok" if self.probe_ok else "invalid key"

    def get_raw_bars(self, code, start, end):
        self.raw_calls.append((code, start, end))
        if self.error is not None:
            raise self.error
        return self.bars

    def close(self):
        self.closed = True


def _config(key="test-key", *, cross=True, threshold=0.5, chain=False):
    return SimpleNamespace(
        fuyao_api_key=key,
        fuyao_enabled=chain,
        fuyao_base_url="https://fuyao.aicubes.cn",
        fuyao_timeout_seconds=20.0,
        fuyao_priority=90,
        fuyao_cross_check_enabled=cross,
        fuyao_cross_check_threshold_pct=threshold,
    )


def _seed(db, *, code="600519", adjustment="none"):
    with db.session_scope() as session:
        for day, close in CLOSES.items():
            session.add(
                StockDaily(
                    code=code,
                    date=day,
                    open=close - 1.0,
                    high=close + 1.0,
                    low=close - 2.0,
                    close=close,
                    volume=10000.0,
                    amount=close * 10000.0,
                    data_source="TushareFetcher",
                    price_adjustment=adjustment,
                )
            )


def _reference_bars(offset_pct=0.0):
    return [
        {
            "date": day,
            "close": close * (1.0 + offset_pct / 100.0),
            "adjustment": "none",
            "source": "fuyao",
        }
        for day, close in CLOSES.items()
    ]


@pytest.fixture(autouse=True)
def _no_diagnostic_side_effects(monkeypatch):
    import src.services.run_diagnostics as rd

    monkeypatch.setattr(
        rd, "record_provider_run", lambda **kwargs: None, raising=False
    )


def _service(db, config, monkeypatch, stub):
    monkeypatch.setattr(
        CrossSourceValidationService, "_build_fetcher", lambda self: stub
    )
    return CrossSourceValidationService(db, config)


def test_missing_key_is_unavailable_and_writes_nothing():
    db = _FakeDB()
    _seed(db)
    svc = CrossSourceValidationService(db, _config(key=""))
    result = svc.run("600519")
    assert result["status"] == "unavailable"
    assert result["items"] == []
    assert svc.list_checks() == []


def test_status_never_leaks_the_key():
    svc = CrossSourceValidationService(_FakeDB(), _config())
    status = svc.status()
    assert status["configured"] is True
    assert status["reference_price_adjustment"] == "none"
    assert "test-key" not in json.dumps(status)
    assert status["policy"] == "compare_only_never_rewrite"


def test_matching_same_basis_prices_are_ok(monkeypatch):
    db = _FakeDB()
    _seed(db)
    stub = _StubFetcher(_reference_bars())
    svc = _service(db, _config(), monkeypatch, stub)
    result = svc.run("600519", dates=[d.isoformat() for d in DATES])

    assert result["status"] == "ok"
    assert result["checked"] == 3
    assert result["divergent"] == 0
    assert result["fail_closed"] is False
    assert len(svc.list_checks()) == 3
    assert all(item["status"] == "ok" for item in result["items"])
    assert stub.closed is True


def test_divergence_fails_closed_without_rewriting_prices(monkeypatch):
    db = _FakeDB()
    _seed(db)
    stub = _StubFetcher(_reference_bars(offset_pct=5.0))
    svc = _service(db, _config(), monkeypatch, stub)
    result = svc.run("600519", dates=[d.isoformat() for d in DATES])

    assert result["status"] == "divergent"
    assert result["fail_closed"] is True
    assert result["divergent"] == 3
    # 本地价格必须原封不动
    with db.get_session() as session:
        rows = session.execute(
            select(StockDaily).where(StockDaily.code == "600519")
        ).scalars().all()
    assert {row.date: row.close for row in rows} == CLOSES
    checks = svc.list_checks()
    assert len(checks) == 3
    assert all(item["status"] == "divergent" for item in checks)
    assert all(item["deviation_pct"] > 0.5 for item in checks)


def test_mixed_local_adjustment_is_skipped_not_normalised(monkeypatch):
    db = _FakeDB()
    _seed(db)
    with db.session_scope() as session:
        session.add(
            StockDaily(
                code="600519",
                date=date(2026, 11, 28),
                close=103.0,
                open=102.0,
                high=104.0,
                low=101.0,
                volume=10000.0,
                amount=1030000.0,
                data_source="AkshareFetcher",
                price_adjustment="forward",
            )
        )
    stub = _StubFetcher(_reference_bars())
    svc = _service(db, _config(), monkeypatch, stub)
    result = svc.run("600519")

    assert result["status"] == "skipped_adjustment_mismatch"
    assert result["local_adjustments"] == ["forward", "none"]
    assert result["items"] == []
    assert stub.raw_calls == []  # 不发起参考源请求
    assert svc.list_checks() == []


def test_missing_reference_is_partial(monkeypatch):
    db = _FakeDB()
    _seed(db)
    stub = _StubFetcher([])
    svc = _service(db, _config(), monkeypatch, stub)
    result = svc.run("600519", dates=[d.isoformat() for d in DATES])
    assert result["status"] == "partial"
    assert result["missing_reference"] == 3
    assert result["fail_closed"] is False


def test_explicit_disable_and_key_probe_failure(monkeypatch):
    db = _FakeDB()
    _seed(db)
    stub = _StubFetcher(_reference_bars())
    svc = _service(db, _config(cross=False), monkeypatch, stub)
    assert svc.run("600519")["status"] == "disabled"

    stub2 = _StubFetcher(_reference_bars(), probe_ok=False)
    svc2 = _service(db, _config(), monkeypatch, stub2)
    assert svc2.run("600519", probe_key=True)["status"] == "key_invalid"


def test_invalid_code_is_rejected_before_any_io():
    svc = CrossSourceValidationService(_FakeDB(), _config())
    with pytest.raises(ValueError):
        svc.run("AAPL")


def test_checks_are_filterable_by_code(monkeypatch):
    db = _FakeDB()
    _seed(db)
    stub = _StubFetcher(_reference_bars())
    svc = _service(db, _config(), monkeypatch, stub)
    svc.run("600519", dates=[d.isoformat() for d in DATES])
    assert len(svc.list_checks(code="600519")) == 3
    assert svc.list_checks(code="000001") == []
