# -*- coding: utf-8 -*-
"""模拟盘域模块回归测试（对应 tick-stock-panel backend/tests/test_paper_trading.py 的核心用例）。

行情读取全部走 domain 的钩子函数，测试内替换为内存实现，不触库不触网。
"""
from __future__ import annotations

from datetime import date

import pytest

from src.paper import auto_rules
from src.paper import domain as paper


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(paper, "BAR_LOOKUP", lambda s, a, d: {"open": 10.5, "close": 11.0})
    monkeypatch.setattr(paper, "PREV_CLOSE_LOOKUP", lambda s, a, d: 10.0)
    monkeypatch.setattr(paper, "INDEX_CLOSE_LOOKUP", lambda d: 4000.0)
    monkeypatch.setattr(paper, "FACTOR_LOOKUP", lambda s, a, d: None)
    return tmp_path


def _next_day(data_dir, account_id, symbol):
    """把持仓 lot 的开仓日期改到昨天，模拟 T+1 解禁。"""
    positions = paper.load_positions(data_dir, account_id)
    for lot in positions[symbol]["lots"]:
        lot["date"] = "2000-01-01"
    paper.atomic_write_text(
        paper._root(data_dir, account_id) / "positions.json",
        __import__("json").dumps({"positions": positions}, ensure_ascii=False),
    )


def test_buy_fill_cash_fee_slippage(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    order, err = paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    assert err is None and order["status"] == "pending"

    events = paper.evaluate_intraday(data_dir, {"600519": 10.0}, account_id="a1")
    assert len(events) == 1
    fill = paper.load_fills(data_dir, "a1")[0]
    assert fill["price"] == pytest.approx(10.005)          # 5bps 买上滑
    assert fill["fee"] == pytest.approx(5.0)               # 最低佣金
    acc = paper.get_account(data_dir, "a1")
    assert acc["cash"] == pytest.approx(100000 - 1000.5 - 5.0, abs=0.01)

    positions = paper.load_positions(data_dir, "a1")
    assert positions["600519"]["qty"] == 100
    assert positions["600519"]["available_qty"] == 0       # T+1 当日不可卖


def test_t1_sell_rejected_then_allowed(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    paper.evaluate_intraday(data_dir, {"600519": 10.0}, account_id="a1")

    _, err = paper.create_order(data_dir, "600519", "sell", account_id="a1", qty=100)
    assert err and "T+1" in err

    _next_day(data_dir, "a1", "600519")
    sell, err = paper.create_order(data_dir, "600519", "sell", account_id="a1", qty=100, order_type="next_open")
    assert err is None and sell["status"] == "pending"
    assert paper.sell_capacity(data_dir, "600519", "a1") == (100, 100)


def test_limit_up_rejected_or_queued(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    # 快照价打到涨停（前收 10 → 涨停 11），5bps 滑点后 >= 11
    paper.evaluate_intraday(data_dir, {"600519": 11.0}, account_id="a1")
    order = paper.load_orders(data_dir, "a1")[0]
    assert order["status"] == "expired" and "涨停" in (order["reason"] or "")

    paper.update_settings(data_dir, "a1", queue_limit_orders=True)
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    paper.evaluate_intraday(data_dir, {"600519": 11.0}, account_id="a1")
    queued = [o for o in paper.load_orders(data_dir, "a1") if o["status"] == "pending"]
    assert queued and queued[0]["postponed"] == 1 and queued[0]["order_type"] == "next_open"


def test_settle_next_open_and_idempotent(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0, order_type="next_open")
    first = paper.settle_day(data_dir, "2026-11-27", account_id="a1")
    assert first["filled"] == 1
    fill = paper.load_fills(data_dir, "a1")[0]
    assert fill["date"] == "2026-11-27"
    assert fill["price"] == pytest.approx(round(10.5 * 1.0005, 4))   # 次日 raw_open + 滑点
    assert first["nav"]["nav"] > 0

    again = paper.settle_day(data_dir, "2026-11-27", account_id="a1")
    assert again.get("already_settled") is True
    assert len(paper.load_fills(data_dir, "a1")) == 1               # 不重复落账


def test_lot_size_and_fund_guard(data_dir):
    paper.create_account(data_dir, 5000, account_id="a1")
    _, err = paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=150, ref_price=10.0)
    assert err and "100" in err
    _, err = paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=1000, ref_price=10.0)
    assert err and "资金不足" in err


def test_auto_rule_cooldown_and_amount(data_dir, monkeypatch):
    paper.create_account(data_dir, 100000, account_id="a1")
    monkeypatch.setattr(paper, "latest_close_prices", lambda data_dir, pairs: {p[0]: 8.0 for p in pairs})
    rule, err = auto_rules.add_rule(data_dir, match_kind="rule", match_id=7, amount=8000, account_id="a1")
    assert err is None and rule["enabled"]
    event = {"kind": "rule", "match_id": 7, "symbol": "000001", "side": "buy", "date": "2026-12-02"}
    assert len(auto_rules.process_events(data_dir, [event], account_id="a1")) == 1
    order = paper.load_orders(data_dir, "a1")[0]
    assert order["qty"] == 1000 and order["order_type"] == "next_open" and order["source"].startswith("auto:")
    assert auto_rules.process_events(data_dir, [event], account_id="a1") == []   # 冷却幂等


def test_round_trip_stats(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    paper.evaluate_intraday(data_dir, {"600519": 10.0}, account_id="a1")
    _next_day(data_dir, "a1", "600519")
    paper.create_order(data_dir, "600519", "sell", account_id="a1", qty=100, order_type="next_open")
    paper.settle_day(data_dir, "2026-11-27", account_id="a1")
    rounds = paper.round_trips(data_dir, "a1")
    assert len(rounds) == 1 and rounds[0]["pnl"] > 0
    stats = paper.stats(data_dir, "a1")
    assert stats["rounds"] == 1 and stats["win_rate"] == 100.0


def test_delete_fail_closed(data_dir):
    paper.create_account(data_dir, 100000, account_id="a1")
    paper.create_order(data_dir, "600519", "buy", account_id="a1", qty=100, ref_price=10.0)
    _, err = paper.delete_account(data_dir, "a1")
    assert err and "force" in err
    summary, err = paper.delete_account(data_dir, "a1", force=True)
    assert err is None and summary["pending_orders"] == 1


def test_resolve_account_id_falls_back_to_only_real_account(data_dir, monkeypatch):
    monkeypatch.delenv("PAPER_DEFAULT_ACCOUNT_ID", raising=False)
    paper.create_account(data_dir, 100000, account_id="dx-hjp")

    assert paper.resolve_account_id(data_dir) == "dx-hjp"
    assert paper.resolve_account_id(data_dir, "") == "dx-hjp"
    assert paper.resolve_account_id(data_dir, "default") == "dx-hjp"


def test_resolve_account_id_prefers_existing_default_and_explicit(data_dir, monkeypatch):
    monkeypatch.delenv("PAPER_DEFAULT_ACCOUNT_ID", raising=False)
    paper.create_account(data_dir, 100000, account_id="dx-hjp")
    paper.create_account(data_dir, 100000, account_id="default")

    assert paper.resolve_account_id(data_dir) == "default"
    assert paper.resolve_account_id(data_dir, "dx-hjp") == "dx-hjp"


def test_resolve_account_id_honours_configured_default(data_dir, monkeypatch):
    paper.create_account(data_dir, 100000, account_id="dx-hjp")
    paper.create_account(data_dir, 100000, account_id="default")
    monkeypatch.setenv("PAPER_DEFAULT_ACCOUNT_ID", "dx-hjp")

    assert paper.resolve_account_id(data_dir, "default") == "dx-hjp"


def test_resolve_account_id_without_accounts_keeps_legacy_default(data_dir, monkeypatch):
    monkeypatch.delenv("PAPER_DEFAULT_ACCOUNT_ID", raising=False)
    assert paper.resolve_account_id(data_dir) == paper.DEFAULT_ACCOUNT_ID
    assert paper.get_account(data_dir, paper.resolve_account_id(data_dir)) is None

