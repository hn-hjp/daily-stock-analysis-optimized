# -*- coding: utf-8 -*-
"""Regression tests for stock_daily price-adjustment isolation.

背景：不同行情源返回的 OHLC 口径不同（前复权 / 不复权），但 ``stock_daily``
按 ``(code, date)`` 唯一，跨源写入会静默互相覆盖，使同一条 K 线序列混入
不同口径的价格，进而扭曲 MA / pct_chg / 选股动量因子 / 回测收益。

本文件覆盖：
1. 口径解析（源名映射、df.attrs 优先、显式参数优先、未知源不猜测）
2. Expand-Contract 迁移与按 data_source 回填存量行
3. 写入守卫：跨口径覆盖被拒绝，同口径刷新正常
4. 应急开关 STOCK_DAILY_ADJUSTMENT_POLICY=allow 可恢复旧行为
5. 存量未标记行被覆盖时顺带打标（自然修复，不算冲突）
6. 读路径按口径过滤 + 混合口径检测
7. 端到端：df.attrs["price_adjustment"] 经 save_daily_data 落库
"""
from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd
import pytest

from src.storage import DatabaseManager


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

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
        df.attrs["price_adjustment"] = adjustment
    return df


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """Fresh isolated SQLite database per test."""
    DatabaseManager.reset_instance()
    monkeypatch.delenv("STOCK_DAILY_ADJUSTMENT_POLICY", raising=False)
    path = tmp_path / "adjust.db"
    manager = DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")
    yield manager, path
    DatabaseManager.reset_instance()


def _row(path, code: str, day: str):
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM stock_daily WHERE code = ? AND date = ?",
            (code, day),
        ).fetchone()


def _all_rows(path, code: str):
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM stock_daily WHERE code = ? ORDER BY date", (code,)
        ).fetchall()


# --------------------------------------------------------------------------
# 1. 口径解析
# --------------------------------------------------------------------------

def test_source_mapping_is_explicit_and_unknown_sources_are_not_guessed():
    from src.core.price_adjustment import (
        FORWARD,
        NONE,
        UNKNOWN,
        SOURCE_ADJUSTMENT,
        resolve_price_adjustment,
    )

    assert SOURCE_ADJUSTMENT["AkshareFetcher"] == FORWARD       # adjust="qfq"
    assert SOURCE_ADJUSTMENT["EfinanceFetcher"] == FORWARD      # fqt=1
    assert SOURCE_ADJUSTMENT["TushareFetcher"] == NONE          # daily(), no adj_factor
    assert resolve_price_adjustment("SomeBrandNewFetcher") == UNKNOWN
    assert resolve_price_adjustment(None) == UNKNOWN


def test_df_attrs_and_explicit_argument_override_source_mapping():
    from src.core.price_adjustment import resolve_price_adjustment

    # TickFlow / TickPlus 的口径由 kline_adjust 动态决定，必须由 attrs 提供
    frame = _frame("2026-01-05", 10.0, adjustment="backward")
    assert resolve_price_adjustment("TickFlowFetcher", frame) == "backward"
    # 显式参数优先级最高（供调用方/运维纠正误标记）
    assert (
        resolve_price_adjustment("AkshareFetcher", frame, explicit="none") == "none"
    )


def test_conflict_rules():
    from src.core.price_adjustment import is_conflict

    assert is_conflict("forward", "none") is True
    assert is_conflict("none", "forward") is True
    assert is_conflict("forward", "forward") is False
    # 存量未标记行不算冲突：允许写入并顺带打标
    assert is_conflict(None, "forward") is False
    assert is_conflict("unknown", "none") is False
    # 新数据口径未知时不做硬拦截，避免未知源造成整条序列断更
    assert is_conflict("forward", "unknown") is False


# --------------------------------------------------------------------------
# 2. 迁移与回填
# --------------------------------------------------------------------------

def test_migration_adds_column_and_marks_legacy_rows_by_source(tmp_path):
    """Simulate a pre-migration table (no price_adjustment column) with legacy rows."""
    from src.core.price_adjustment import FORWARD, NONE, UNKNOWN

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE stock_daily ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, code VARCHAR(10) NOT NULL, "
            "date DATE NOT NULL, open FLOAT, high FLOAT, low FLOAT, close FLOAT, "
            "volume FLOAT, amount FLOAT, pct_chg FLOAT, ma5 FLOAT, ma10 FLOAT, "
            "ma20 FLOAT, volume_ratio FLOAT, data_source VARCHAR(50), "
            "canonical_id VARCHAR(32), created_at DATETIME, updated_at DATETIME, "
            "CONSTRAINT uix_code_date UNIQUE (code, date))"
        )
        for i, (day, src) in enumerate(
            [
                ("2026-01-01", "AkshareFetcher"),
                ("2026-01-02", "TushareFetcher"),
                ("2026-01-03", "MysteryFetcher"),
            ]
        ):
            conn.execute(
                "INSERT INTO stock_daily (code, date, close, data_source) VALUES (?,?,?,?)",
                ("600519", day, 10.0 + i, src),
            )
        conn.commit()

    DatabaseManager.reset_instance()
    DatabaseManager(db_url=f"sqlite:///{path.as_posix()}")

    with sqlite3.connect(path) as conn:
        actual_cols = [r[1] for r in conn.execute("PRAGMA table_info(stock_daily)")]
        rows = conn.execute(
            "SELECT date, price_adjustment FROM stock_daily ORDER BY date"
        ).fetchall()
        indexes = {
            r[1] for r in conn.execute("PRAGMA index_list(stock_daily)")
        }

    assert "price_adjustment" in actual_cols
    assert rows == [
        ("2026-01-01", FORWARD),
        ("2026-01-02", NONE),
        ("2026-01-03", UNKNOWN),
    ]
    assert "ix_stock_daily_price_adjustment" in indexes
    DatabaseManager.reset_instance()


# --------------------------------------------------------------------------
# 3-5. 写入守卫
# --------------------------------------------------------------------------

def test_guard_rejects_cross_adjustment_overwrite_but_allows_same_source_refresh(db):
    manager, path = db

    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    assert _row(path, "600519", "2026-01-05")["price_adjustment"] == "forward"

    # 不复权源尝试覆盖同一天 -> 守卫拒绝，保留原始 OHLC 与来源
    manager.save_daily_data(_frame("2026-01-05", 11.0), "600519", "TushareFetcher")
    row = _row(path, "600519", "2026-01-05")
    assert row["close"] == 10.0, "cross-adjustment overwrite must not change OHLC"
    assert row["data_source"] == "AkshareFetcher"
    assert row["price_adjustment"] == "forward"

    # 同一口径刷新（盘中数据更新）仍然生效
    manager.save_daily_data(_frame("2026-01-05", 10.5), "600519", "AkshareFetcher")
    assert _row(path, "600519", "2026-01-05")["close"] == 10.5


def test_guard_allows_new_dates_with_a_different_adjustment_but_marks_profile_mixed(db):
    """Guard is per (code, date); new dates are still written and the mix is visible."""
    manager, path = db

    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    manager.save_daily_data(_frame("2026-01-06", 11.0), "600519", "TushareFetcher")

    rows = _all_rows(path, "600519")
    assert [r["price_adjustment"] for r in rows] == ["forward", "none"]
    profile = manager.get_daily_adjustment_profile("600519")
    assert profile["mixed"] is True
    assert profile["adjustments"] == ["forward", "none"]


def test_allow_policy_restores_legacy_overwrite_behavior(db, monkeypatch):
    manager, path = db
    monkeypatch.setenv("STOCK_DAILY_ADJUSTMENT_POLICY", "allow")

    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    manager.save_daily_data(_frame("2026-01-05", 11.0), "600519", "TushareFetcher")

    row = _row(path, "600519", "2026-01-05")
    assert row["close"] == 11.0
    assert row["price_adjustment"] == "none"


def test_unmarked_legacy_row_is_overwritten_and_backfilled(db):
    """Legacy NULL rows are not treated as conflicts; they get a real marker."""
    manager, path = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE stock_daily SET price_adjustment = NULL WHERE code='600519'"
        )
        conn.commit()

    manager.save_daily_data(_frame("2026-01-05", 11.0), "600519", "TushareFetcher")
    row = _row(path, "600519", "2026-01-05")
    assert row["close"] == 11.0
    assert row["price_adjustment"] == "none"


# --------------------------------------------------------------------------
# 6. 读路径
# --------------------------------------------------------------------------

def test_read_paths_can_filter_by_adjustment(db):
    manager, path = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    manager.save_daily_data(_frame("2026-01-06", 11.0), "600519", "TushareFetcher")

    fwd = manager.get_data_range(
        "600519", date(2026, 1, 1), date(2026, 1, 31), price_adjustment="forward"
    )
    raw = manager.get_data_range(
        "600519", date(2026, 1, 1), date(2026, 1, 31), price_adjustment="none"
    )
    assert [r.close for r in fwd] == [10.0]
    assert [r.close for r in raw] == [11.0]

    latest_fwd = manager.get_latest_data("600519", days=5, price_adjustment="forward")
    assert [r.close for r in latest_fwd] == [10.0]
    # 默认行为不变
    assert len(manager.get_data_range("600519", date(2026, 1, 1), date(2026, 1, 31))) == 2


def test_analysis_context_exposes_adjustment_and_flags_mismatch(db, caplog):
    manager, path = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    manager.save_daily_data(_frame("2026-01-06", 11.0), "600519", "TushareFetcher")

    with caplog.at_level("WARNING"):
        context = manager.get_analysis_context("600519", target_date=date(2026, 1, 6))

    assert context["today"]["price_adjustment"] == "none"
    assert context["price_adjustment_mismatch"] is True
    assert "复权口径" in caplog.text or "adjustment" in caplog.text.lower()


# --------------------------------------------------------------------------
# 7. 端到端：fetcher attrs -> DB
# --------------------------------------------------------------------------

def test_dynamic_source_adjustment_from_attrs_is_persisted(db):
    """TickFlow/TickPlus kline_adjust is dynamic; attrs must survive into the DB."""
    manager, path = db
    frame = _frame("2026-01-05", 10.0, adjustment="forward")
    assert frame.attrs["price_adjustment"] == "forward"

    manager.save_daily_data(frame, "600519", "TickFlowFetcher")
    assert _row(path, "600519", "2026-01-05")["price_adjustment"] == "forward"

    # 同日换一个动态源且口径不同 -> 被守卫拦截
    conflicting = _frame("2026-01-05", 12.0, adjustment="none")
    manager.save_daily_data(conflicting, "600519", "TickPlusFetcher")
    assert _row(path, "600519", "2026-01-05")["close"] == 10.0


def test_to_dict_contains_adjustment(db):
    manager, path = db
    manager.save_daily_data(_frame("2026-01-05", 10.0), "600519", "AkshareFetcher")
    bar = manager.get_latest_data("600519", days=1)[0]
    assert bar.to_dict()["price_adjustment"] == "forward"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
