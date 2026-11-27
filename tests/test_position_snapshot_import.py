# -*- coding: utf-8 -*-
"""Tests for broker holdings-snapshot import (方正 资金股份查询.xls)."""

from __future__ import annotations

import unittest
from datetime import date
from typing import Any, Dict, List

from src.services.portfolio_import_service import PortfolioImportService

SNAPSHOT_TEXT = (
    '="币种"\t="余额"\t="可用"\n'
    '="人民币"\t="105.00"\t="105.00"\n'
    "\n"
    '="证券代码"\t="证券名称"\t="证券数量"\t="可卖数量"\t="参考成本价"\t="当前价"\t="最新市值"\t="交易所名称"\n'
    '="600221"\t="海航控股"\t20000.00\t20000.00\t0.7056\t1.160\t23200.00\t="上海A股"\n'
    '="000338"\t="潍柴动力"\t100.00\t100.00\t-349.7790\t18.260\t1826.00\t="深圳A股"\n'
    '="合计"\t\t20100\t\t\t\t\t\n'
)


class _FakePortfolioService:
    def __init__(self, positions: List[Dict[str, Any]] | None = None):
        self.positions = positions or []
        self.trades: List[Dict[str, Any]] = []

    def get_portfolio_snapshot(self, **_: Any) -> Dict[str, Any]:
        return {"accounts": [{"positions": self.positions}]}

    def record_trade(self, **kwargs: Any) -> None:
        self.trades.append(kwargs)


class _FakeRepo:
    def __init__(self):
        self.uids: set[str] = set()

    def has_trade_uid(self, account_id: int, trade_uid: str) -> bool:
        return trade_uid in self.uids


def _snapshot_bytes() -> bytes:
    return SNAPSHOT_TEXT.encode("gbk")


class PositionSnapshotImportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.service = _FakePortfolioService()
        self.repo = _FakeRepo()
        self.importer = PortfolioImportService(portfolio_service=self.service, repo=self.repo)

    def test_parse_gbk_snapshot_with_formula_cells(self) -> None:
        parsed = self.importer.parse_position_snapshot(broker="fangzheng", content=_snapshot_bytes())

        self.assertEqual(parsed["broker"], "fangzheng")
        # Both real holdings import: the negative-cost row becomes a zero-cost (paid-back) position.
        self.assertEqual(parsed["record_count"], 2)
        self.assertEqual(parsed["error_count"], 0)
        self.assertEqual(parsed["warning_count"], 1)
        first = next(item for item in parsed["records"] if item["symbol"] == "600221")
        self.assertEqual(first["name"], "海航控股")
        self.assertEqual(first["quantity"], 20000.0)
        self.assertEqual(first["cost_price"], 0.7056)
        self.assertEqual(first["market"], "cn")
        paid_back = next(item for item in parsed["records"] if item["symbol"] == "000338")
        self.assertEqual(paid_back["cost_price"], 0.0)
        self.assertEqual(paid_back["quantity"], 100.0)
        self.assertIn("000338", parsed["warnings"][0])

    def test_parse_rejects_missing_header(self) -> None:
        with self.assertRaises(ValueError):
            self.importer.parse_position_snapshot(
                broker="fangzheng",
                content="随便一段文字\n没有表头\n".encode("gbk"),
            )

    def test_unknown_broker_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.importer.parse_position_snapshot(broker="nosuch", content=_snapshot_bytes())

    def test_commit_skips_existing_holding_and_dry_run_writes_nothing(self) -> None:
        parsed = self.importer.parse_position_snapshot(broker="fangzheng", content=_snapshot_bytes())
        records = list(parsed["records"])
        records.append(
            {
                "symbol": "605598",
                "name": "上海港湾",
                "quantity": 1000.0,
                "cost_price": 22.8152,
                "last_price": 19.06,
                "market": "cn",
                "currency": "CNY",
                "source_line": 7,
            }
        )
        self.service.positions = [{"symbol": "605598", "quantity": 1000.0}]

        result = self.importer.commit_position_snapshot(
            account_id=1,
            broker="fangzheng",
            records=records,
            as_of=date(2026, 11, 26),
            dry_run=True,
        )

        self.assertEqual(result["inserted_count"], 2)
        self.assertEqual(result["skipped_existing_count"], 1)
        self.assertEqual(result["failed_count"], 0)
        self.assertEqual(self.service.trades, [])

    def test_commit_creates_opening_buy_with_idempotent_uid(self) -> None:
        parsed = self.importer.parse_position_snapshot(broker="fangzheng", content=_snapshot_bytes())

        result = self.importer.commit_position_snapshot(
            account_id=1,
            broker="fangzheng",
            records=list(parsed["records"]),
            as_of=date(2026, 11, 26),
        )

        self.assertEqual(result["inserted_count"], 2)
        self.assertEqual(len(self.service.trades), 2)
        trade = next(item for item in self.service.trades if item["symbol"] == "600221")
        self.assertEqual(trade["side"], "buy")
        self.assertEqual(trade["quantity"], 20000.0)
        self.assertEqual(trade["price"], 0.7056)
        self.assertEqual(trade["trade_date"], date(2026, 11, 26))
        self.assertEqual(trade["trade_uid"], "position-snapshot:fangzheng:600221:2026-11-26")
        paid_back = next(item for item in self.service.trades if item["symbol"] == "000338")
        self.assertEqual(paid_back["price"], 0.0)

        # Re-running the same snapshot must dedupe instead of doubling the position.
        second = self.importer.commit_position_snapshot(
            account_id=1,
            broker="fangzheng",
            records=[],
            as_of=date(2026, 11, 26),
        )
        self.assertEqual(second["inserted_count"], 0)


if __name__ == "__main__":
    unittest.main()
