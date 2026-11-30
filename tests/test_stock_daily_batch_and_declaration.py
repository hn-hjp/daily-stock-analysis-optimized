# -*- coding: utf-8 -*-
"""Batch 2 / A4 + B2: ingestion batch identity and source-declared adjustment.

Borrowed design from tick-stock-panel ``tivelo_data/publications.py`` (version
journal) and ``data_providers/capabilities.py`` (explicit capability
declaration), reduced to one column + two class attributes.
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.base import BaseFetcher
from data_provider.tushare_fetcher import TushareFetcher
from src.core import price_adjustment as pa
from src.storage import DatabaseManager, StockDaily


def _frame(day: str, close: float, *, adjustment: str | None = None) -> pd.DataFrame:
    df = pd.DataFrame(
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
    if adjustment is not None:
        df.attrs[pa.ATTR_KEY] = adjustment
    return df


@pytest.fixture()
def db(tmp_path, monkeypatch):
    DatabaseManager.reset_instance()
    monkeypatch.delenv("STOCK_DAILY_ADJUSTMENT_POLICY", raising=False)
    path = tmp_path / "batch.db"
    manager = DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")
    yield manager, path
    DatabaseManager.reset_instance()


# --------------------------------------------------------------------------
# B2: source-declared adjustment contract
# --------------------------------------------------------------------------

def test_declared_adjustment_overrides_static_source_map() -> None:
    assert pa.resolve_price_adjustment("AkshareFetcher") == pa.FORWARD
    assert (
        pa.resolve_price_adjustment("AkshareFetcher", declared="backward")
        == pa.BACKWARD
    )


def test_declared_adjustment_arrives_via_dataframe_attrs() -> None:
    df = _frame("2026-01-05", 10.0)
    df.attrs[pa.DECLARED_ATTR_KEY] = "none"
    assert pa.resolve_price_adjustment("AkshareFetcher", df) == pa.NONE


def test_dynamic_marker_wins_over_declaration() -> None:
    df = _frame("2026-01-05", 10.0, adjustment="backward")
    df.attrs[pa.DECLARED_ATTR_KEY] = "none"
    assert pa.resolve_price_adjustment("AkshareFetcher", df) == pa.BACKWARD


def test_invalid_declaration_falls_back_to_source_map() -> None:
    assert (
        pa.resolve_price_adjustment("TushareFetcher", declared="nonsense")
        == pa.NONE
    )
    assert pa.resolve_price_adjustment("UnknownFetcher", declared=None) == pa.UNKNOWN


def test_explicit_argument_has_highest_priority() -> None:
    df = _frame("2026-01-05", 10.0, adjustment="backward")
    df.attrs[pa.DECLARED_ATTR_KEY] = "none"
    assert (
        pa.resolve_price_adjustment("AkshareFetcher", df, explicit="none", declared="backward")
        == pa.NONE
    )


def test_apply_declared_adjustment_respects_dynamic_marker() -> None:
    class Stub:
        declared_price_adjustment = "backward"
        declared_adjustment_basis = "unit test"

    df = _frame("2026-01-05", 10.0)
    BaseFetcher._apply_declared_adjustment(Stub(), df)
    assert df.attrs[pa.DECLARED_ATTR_KEY] == "backward"
    assert df.attrs[pa.DECLARED_BASIS_ATTR_KEY] == "unit test"

    dynamic = _frame("2026-01-05", 10.0, adjustment="forward")
    BaseFetcher._apply_declared_adjustment(Stub(), dynamic)
    assert pa.DECLARED_ATTR_KEY not in dynamic.attrs


def test_apply_declared_adjustment_is_noop_without_declaration() -> None:
    class Stub:
        declared_price_adjustment = None
        declared_adjustment_basis = ""

    df = _frame("2026-01-05", 10.0)
    BaseFetcher._apply_declared_adjustment(Stub(), df)
    assert pa.DECLARED_ATTR_KEY not in df.attrs


def test_real_fetchers_declare_their_contract() -> None:
    assert TushareFetcher.declared_price_adjustment == pa.NONE
    assert AkshareFetcher.declared_price_adjustment == pa.FORWARD
    assert TushareFetcher.declared_adjustment_basis
    assert AkshareFetcher.declared_adjustment_basis
    assert (
        pa.resolve_price_adjustment(
            "TushareFetcher", declared=TushareFetcher.declared_price_adjustment
        )
        == pa.NONE
    )


# --------------------------------------------------------------------------
# A4: content-derived batch identity
# --------------------------------------------------------------------------

def test_batch_id_is_deterministic_and_content_sensitive() -> None:
    first = _frame("2026-01-05", 10.0)
    same = _frame("2026-01-05", 10.0)
    changed = _frame("2026-01-05", 11.0)
    a = DatabaseManager._derive_source_batch_id("000001", "TushareFetcher", pa.NONE, first)
    b = DatabaseManager._derive_source_batch_id("000001", "TushareFetcher", pa.NONE, same)
    c = DatabaseManager._derive_source_batch_id("000001", "TushareFetcher", pa.NONE, changed)
    assert a == b
    assert a != c
    assert a.startswith("b") and len(a) == 25


def test_batch_id_is_insensitive_to_row_order() -> None:
    df = pd.concat([_frame("2026-01-05", 10.0), _frame("2026-01-06", 11.0)], ignore_index=True)
    reversed_df = df.iloc[::-1].reset_index(drop=True)
    assert DatabaseManager._derive_source_batch_id("000001", "S", pa.NONE, df) == (
        DatabaseManager._derive_source_batch_id("000001", "S", pa.NONE, reversed_df)
    )


def test_save_daily_data_tags_all_rows_with_one_batch(db) -> None:
    manager, _ = db
    df = pd.concat(
        [_frame("2026-01-05", 10.0), _frame("2026-01-06", 11.0)], ignore_index=True
    )
    manager.save_daily_data(df, "000001", data_source="TushareFetcher")
    with manager.get_session() as session:
        rows = session.query(StockDaily).order_by(StockDaily.date).all()
    assert len(rows) == 2
    assert rows[0].source_batch_id
    assert rows[0].source_batch_id == rows[1].source_batch_id
    assert "source_batch_id" in rows[0].to_dict()


def test_explicit_batch_id_is_honoured(db) -> None:
    manager, _ = db
    manager.save_daily_data(
        _frame("2026-01-05", 10.0),
        "000001",
        data_source="TushareFetcher",
        source_batch_id="rebuild-20261129-000001",
    )
    with manager.get_session() as session:
        row = session.query(StockDaily).one()
    assert row.source_batch_id == "rebuild-20261129-000001"


def test_self_healing_migration_backfills_null_batches(db) -> None:
    manager, path = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "000001", data_source="TushareFetcher")
    with manager._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET source_batch_id = NULL"
        )
    manager._ensure_stock_daily_source_batch_id()
    with manager._engine.connect() as connection:
        nulls = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM stock_daily WHERE source_batch_id IS NULL"
        ).scalar()
        marker = connection.exec_driver_sql(
            "SELECT source_batch_id FROM stock_daily LIMIT 1"
        ).scalar()
    assert nulls == 0
    assert str(marker).startswith("legacy:TushareFetcher:")


def test_integrity_report_includes_batch_state(db) -> None:
    manager, _ = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "000001", data_source="TushareFetcher")
    report = manager.get_stock_daily_integrity_report()
    assert report["status"] == "clean"
    assert report["distinct_source_batches"] >= 1
    assert report["unlabelled_batch_rows"] == 0
    assert report["null_price_adjustment_rows"] == 0


def test_cross_adjustment_guard_still_blocks_after_batch_change(db) -> None:
    manager, _ = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "000001", data_source="AkshareFetcher")
    manager.save_daily_data(_frame("2026-01-05", 99.0), "000001", data_source="TushareFetcher")
    with manager.get_session() as session:
        row = session.query(StockDaily).one()
    assert row.close == 10.0
    assert row.price_adjustment == pa.FORWARD


# --------------------------------------------------------------------------
# A4: window-level batch diagnostics (never drops bars)
# --------------------------------------------------------------------------

class _Bar:
    def __init__(self, batch: str | None, adjustment: str = "none") -> None:
        self.source_batch_id = batch
        self.price_adjustment = adjustment
        self.date = date(2026, 1, 5)


def test_assess_window_batches_detects_mixed_and_unlabelled() -> None:
    info = pa.assess_window_batches([_Bar("b1"), _Bar("b1"), _Bar("b2"), _Bar(None)])
    assert info["applicable"] is True
    assert info["mixed"] is True
    assert info["batch_ids"] == ["b1", "b2"]
    assert info["distinct_batches"] == 2
    assert info["unlabelled_bars"] == 1


def test_assess_window_batches_not_applicable_on_legacy_objects() -> None:
    class Legacy:
        price_adjustment = "none"

    info = pa.assess_window_batches([Legacy(), Legacy()])
    assert info["applicable"] is False
    assert info["mixed"] is False


def test_select_consistent_bars_reports_batches_without_dropping() -> None:
    bars = [_Bar("b1"), _Bar("b1"), _Bar("b2")]
    kept, info = pa.select_consistent_bars(bars)
    assert kept == bars
    assert info["dropped"] == 0
    assert info["mixed_batches"] is True
    assert info["batch_ids"] == ["b1", "b2"]
    assert info["batch_assessment"]["applicable"] is True
