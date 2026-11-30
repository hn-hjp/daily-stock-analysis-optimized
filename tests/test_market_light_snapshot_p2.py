# -*- coding: utf-8 -*-
"""P2: market-light facts are persisted once and only read backwards in evidence."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.services.backtest_evidence_service import BacktestEvidenceService  # noqa: E402
from src.services import market_light_snapshot_service as mlss  # noqa: E402
from src.storage import (  # noqa: E402
    BacktestEvidence,
    Base,
    MarketLightDailySnapshot,
    StockDaily,
)


class _FakeDB:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite://")
        Base.metadata.create_all(
            self._engine,
            tables=[
                StockDaily.__table__,
                BacktestEvidence.__table__,
                MarketLightDailySnapshot.__table__,
            ],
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


def _payload(trade_date: str, score: int) -> dict:
    return {
        "region": "cn",
        "trade_date": trade_date,
        "status": "green" if score >= 60 else "yellow",
        "score": score,
        "label": "可进攻" if score >= 60 else "需观察",
        "temperature_label": "偏热" if score >= 60 else "中性",
        "reasons": ["测试快照"],
        "guidance": "仅作事实证据",
        "dimensions": {
            "breadth": {"score": score, "available": True},
            "index": {"score": score, "available": True},
            "limit": {"score": score, "available": True},
        },
        "data_quality": "ok",
    }


def test_sync_is_idempotent_and_list_is_readable(monkeypatch) -> None:
    db = _FakeDB()
    service = mlss.MarketLightSnapshotService(db)
    monkeypatch.setattr(
        mlss,
        "build_current_snapshot",
        lambda region: _payload("2026-11-28", 66),
    )

    first = service.sync_current("cn")
    second = service.sync_current("cn")

    assert first["action"] == "inserted"
    assert second["action"] == "unchanged"
    assert first["snapshot"]["payload"]["score"] == 66
    items = service.list_snapshots()
    assert len(items) == 1
    assert service.get("cn", "2026-11-28") is not None
    assert service.get("cn", "2026-11-27") is None


def test_backtest_evidence_uses_only_snapshot_at_or_before_analysis_date(monkeypatch) -> None:
    db = _FakeDB()
    service = mlss.MarketLightSnapshotService(db)
    payloads = [
        _payload("2026-11-28", 61),
        _payload("2026-11-30", 72),
    ]
    monkeypatch.setattr(
        mlss,
        "build_current_snapshot",
        lambda region: payloads.pop(0),
    )
    service.sync_current("cn")
    service.sync_current("cn")

    resolved = service.resolve_for_backtest(
        ["2026-11-27", "2026-11-29", "2026-11-30"], region="cn"
    )
    assert resolved["status"] == "partial"
    assert resolved["covered_dates"] == 2
    matched = {entry["analysis_date"]: entry["matched_trade_date"] for entry in resolved["entries"]}
    assert matched["2026-11-27"] is None
    assert matched["2026-11-29"] == "2026-11-28"
    assert matched["2026-11-30"] == "2026-11-30"
    assert len(resolved["sha256"]) == 64


def test_evidence_record_attaches_market_context(monkeypatch) -> None:
    db = _FakeDB()
    mlss.MarketLightSnapshotService(db)
    monkeypatch.setattr(
        mlss,
        "build_current_snapshot",
        lambda region: _payload("2026-11-30", 72),
    )
    mlss.MarketLightSnapshotService(db).sync_current("cn")

    evidence = BacktestEvidenceService(db).record(
        run_id="p2-market",
        parameters={"code": "600519", "eval_window_days": 1},
        stats={"processed": 1, "saved": 1, "completed": 1, "applied_eval_window_days": 1},
        analysis_dates=["2026-11-30"],
    )
    assert evidence is not None
    market = evidence["details"]["market_context"]
    assert market["status"] == "available"
    assert market["entries"][0]["snapshot"]["payload"]["score"] == 72
    assert "不参与评分" in market["limitation"]
