# -*- coding: utf-8 -*-
"""Batch 3 / A2: lightweight backtest evidence chain.

Verifies the four fingerprint classes, the combined hash, the three
limitations, and fail-open behaviour when a legacy run has no evidence.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.services.backtest_evidence_service import (
    LIMITATIONS,
    BacktestEvidenceService,
)
from src.storage import DatabaseManager


def _frame(day: str, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [pd.Timestamp(day)],
            "open": [close - 0.1],
            "high": [close + 0.1],
            "low": [close - 0.2],
            "close": [close],
            "volume": [1000.0],
            "amount": [close * 1000.0],
            "pct_chg": [1.0],
        }
    )


@pytest.fixture()
def db(tmp_path):
    DatabaseManager.reset_instance()
    path = tmp_path / "evidence.db"
    manager = DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")
    yield manager
    DatabaseManager.reset_instance()


PARAMS = {
    "code": None,
    "force": True,
    "eval_window_days": 1,
    "min_age_days": 0,
    "analysis_date_from": None,
    "analysis_date_to": None,
    "limit": 200,
    "engine_version": "v1.1",
    "neutral_band_pct": 2.0,
}
STATS = {
    "processed": 41,
    "saved": 41,
    "completed": 20,
    "insufficient": 21,
    "errors": 0,
    "applied_eval_window_days": 1,
    "message": None,
    "diagnostics": {},
}


def test_record_returns_four_fingerprints_and_limitations(db) -> None:
    service = BacktestEvidenceService(db)
    payload = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    assert payload is not None
    fp = payload["fingerprints"]
    for key in ("data_sha256", "config_sha256", "code_sha256", "runtime_sha256", "reproducibility_sha256"):
        assert len(fp[key]) == 64
    assert payload["limitations"] == list(LIMITATIONS)
    assert len(payload["limitations"]) == 3
    assert payload["completed"] == 20
    assert payload["engine_version"] == "v1.1"
    assert payload["data_snapshot"]["bar_count"] == 0


def test_same_inputs_produce_identical_fingerprints(db) -> None:
    service = BacktestEvidenceService(db)
    first = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    second = service.record(run_id="run-B", parameters=PARAMS, stats=STATS)
    assert first is not None and second is not None
    assert first["run_id"] != second["run_id"]
    for key in ("data_sha256", "config_sha256", "code_sha256", "runtime_sha256", "reproducibility_sha256"):
        assert first["fingerprints"][key] == second["fingerprints"][key]


def test_changed_bar_changes_data_fingerprint_only(db) -> None:
    service = BacktestEvidenceService(db)
    before = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    db.save_daily_data(_frame("2026-01-05", 10.0), "000001", data_source="TushareFetcher")
    after = service.record(run_id="run-C", parameters=PARAMS, stats=STATS)
    assert before is not None and after is not None
    assert before["fingerprints"]["data_sha256"] != after["fingerprints"]["data_sha256"]
    assert after["data_snapshot"]["bar_count"] == 1
    assert after["data_snapshot"]["date_range_start"] == "2026-01-05"
    assert before["fingerprints"]["config_sha256"] == after["fingerprints"]["config_sha256"]
    assert before["fingerprints"]["code_sha256"] == after["fingerprints"]["code_sha256"]
    assert before["fingerprints"]["runtime_sha256"] == after["fingerprints"]["runtime_sha256"]


def test_changed_config_changes_config_fingerprint_only(db) -> None:
    service = BacktestEvidenceService(db)
    before = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    changed = dict(PARAMS, eval_window_days=5)
    after = service.record(run_id="run-D", parameters=changed, stats=STATS)
    assert before is not None and after is not None
    assert before["fingerprints"]["config_sha256"] != after["fingerprints"]["config_sha256"]
    assert before["fingerprints"]["data_sha256"] == after["fingerprints"]["data_sha256"]


def test_adjustment_and_batch_are_part_of_data_fingerprint(db) -> None:
    service = BacktestEvidenceService(db)
    df = _frame("2026-01-05", 10.0)
    db.save_daily_data(df, "000001", data_source="TushareFetcher", source_batch_id="batch-1")
    first = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    db.save_daily_data(
        _frame("2026-01-05", 10.0),
        "000001",
        data_source="TushareFetcher",
        price_adjustment="none",
        source_batch_id="batch-2",
    )
    second = service.record(run_id="run-B", parameters=PARAMS, stats=STATS)
    assert first is not None and second is not None
    assert first["fingerprints"]["data_sha256"] != second["fingerprints"]["data_sha256"]


def test_get_returns_same_payload_and_missing_is_none(db) -> None:
    service = BacktestEvidenceService(db)
    recorded = service.record(run_id="run-A", parameters=PARAMS, stats=STATS)
    assert recorded is not None
    fetched = service.get("run-A")
    assert fetched is not None
    assert fetched["fingerprints"] == recorded["fingerprints"]
    assert fetched["limitations"] == recorded["limitations"]
    assert service.get("no-such-run") is None
    assert service.get("") is None
    assert service.get("x" * 100) is None


def test_code_fingerprint_covers_key_files() -> None:
    result = BacktestEvidenceService.compute_code_fingerprint(None)
    assert any("backtest_engine.py" in key for key in result["files"])
    assert all(len(value) == 64 for value in result["files"].values())


def test_runtime_fingerprint_is_stable() -> None:
    first = BacktestEvidenceService.compute_runtime_fingerprint()
    second = BacktestEvidenceService.compute_runtime_fingerprint()
    assert first == second
    assert "pandas" in first["runtime"]["versions"]
