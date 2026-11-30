# -*- coding: utf-8 -*-
"""Batch 1 / B3: boot-time migration log + read-only integrity report.

Borrowed design from tick-stock-panel ``services/data_integrity.py``
(``boot_integrity_check``) and ``services/integrity_check.py`` (status
``clean / issues / uncertain / empty``). Lightweight: no schema change.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from api.v1.endpoints.data import get_daily_integrity
from src.storage import DatabaseManager

REPORT = {
    "status": "issues",
    "total_rows": 5124,
    "price_adjustment_counts": {"forward": 2404, "none": 2720},
    "null_price_adjustment_rows": 0,
    "mixed_codes": ["000338", "000932", "002024", "002148"],
    "mixed_code_count": 4,
    "index_present": True,
    "recent_trading_dates": ["2026-11-27"],
    "codes_missing_recent_bars": {},
    "notes": [],
}


class IntegrityReportShapeTestCase(unittest.TestCase):
    def test_report_from_real_database_has_full_shape(self) -> None:
        report = DatabaseManager.get_instance().get_stock_daily_integrity_report()
        required = {
            "checked_at",
            "status",
            "total_rows",
            "price_adjustment_counts",
            "null_price_adjustment_rows",
            "mixed_codes",
            "mixed_code_count",
            "index_present",
            "recent_trading_dates",
            "codes_missing_recent_bars",
            "notes",
        }
        self.assertTrue(required.issubset(report))
        self.assertIn(report["status"], {"clean", "issues", "uncertain", "empty"})
        self.assertIsInstance(report["index_present"], bool)
        self.assertIsInstance(report["mixed_codes"], list)
        self.assertEqual(report["mixed_code_count"], len(report["mixed_codes"]))
        if report["status"] in {"clean", "issues"}:
            self.assertEqual(
                sum(report["price_adjustment_counts"].values()), report["total_rows"]
            )

    def test_report_is_idempotent_and_read_only(self) -> None:
        db = DatabaseManager.get_instance()
        first = db.get_stock_daily_integrity_report()
        second = db.get_stock_daily_integrity_report()
        first.pop("checked_at", None)
        second.pop("checked_at", None)
        self.assertEqual(first, second)

    def test_endpoint_returns_the_same_report(self) -> None:
        stub = MagicMock()
        stub.get_stock_daily_integrity_report.return_value = REPORT
        self.assertEqual(get_daily_integrity(db_manager=stub), REPORT)
        stub.get_stock_daily_integrity_report.assert_called_once_with()


class BootMigrationLogTestCase(unittest.TestCase):
    def _stub_manager(self):
        manager = object.__new__(DatabaseManager)
        manager._engine = MagicMock()
        manager._is_sqlite_engine = True
        return manager

    def test_success_path_emits_info_log(self) -> None:
        manager = self._stub_manager()
        with patch("src.storage.inspect") as mocked_inspect:
            mocked_inspect.return_value.has_table.return_value = True
            mocked_inspect.return_value.get_columns.return_value = [
                {"name": "id"},
                {"name": "price_adjustment"},
            ]
            with patch.object(
                DatabaseManager, "_backfill_stock_daily_price_adjustment", lambda self: None
            ), patch.object(
                DatabaseManager, "get_stock_daily_integrity_report", return_value=REPORT
            ):
                with self.assertLogs("src.storage", level="INFO") as captured:
                    manager._ensure_stock_daily_price_adjustment()
        joined = "\n".join(captured.output)
        self.assertIn("migration OK", joined)
        self.assertIn("status=issues", joined)
        self.assertIn("000338", joined)
        self.assertIn("index=True", joined)

    def test_report_failure_does_not_break_migration(self) -> None:
        manager = self._stub_manager()
        with patch("src.storage.inspect") as mocked_inspect:
            mocked_inspect.return_value.has_table.return_value = True
            mocked_inspect.return_value.get_columns.return_value = [
                {"name": "price_adjustment"}
            ]
            with patch.object(
                DatabaseManager, "_backfill_stock_daily_price_adjustment", lambda self: None
            ), patch.object(
                DatabaseManager,
                "get_stock_daily_integrity_report",
                side_effect=RuntimeError("diagnostic boom"),
            ):
                with self.assertLogs("src.storage", level="WARNING") as captured:
                    manager._ensure_stock_daily_price_adjustment()
        self.assertIn("diagnostic boom", "\n".join(captured.output))
        manager._engine.begin.assert_called_once()

    def test_missing_column_is_reported_as_uncertain(self) -> None:
        manager = self._stub_manager()
        with patch("src.storage.inspect") as mocked_inspect:
            mocked_inspect.return_value.has_table.return_value = True
            mocked_inspect.return_value.get_columns.return_value = [{"name": "id"}]
            report = manager.get_stock_daily_integrity_report()
        self.assertEqual(report["status"], "uncertain")
        self.assertTrue(any("尚未迁移" in n for n in report["notes"]))

    def test_missing_table_is_reported_as_uncertain(self) -> None:
        manager = self._stub_manager()
        with patch("src.storage.inspect") as mocked_inspect:
            mocked_inspect.return_value.has_table.return_value = False
            report = manager.get_stock_daily_integrity_report()
        self.assertEqual(report["status"], "uncertain")
        self.assertTrue(any("表不存在" in n for n in report["notes"]))


if __name__ == "__main__":
    unittest.main()
