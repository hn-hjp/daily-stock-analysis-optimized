# -*- coding: utf-8 -*-
# Derived from AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf.
# Licensed under Apache-2.0 and modified for daily_stock_analysis.
"""Tests for the user-authored custom screening strategy store.

Covers directory isolation, create/read/update/delete round-trips, built-in
protection, path-traversal rejection, validation-before-write, duplicate
guards, and the merged catalog overlay. Environment variables are restored
automatically by the conftest isolation fixture.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from src.services.screening import custom_strategy_store
from src.services.screening.custom_strategy_store import StrategyStoreError
from src.services.screening.strategy import load_all_strategies_merged


def _yaml(name: str, *, description: str = "unit test strategy", pe_max: int = 20) -> str:
    return f"""name: {name}
display_name: {name}
description: {description}
version: "1.0"
category: value
tags: [custom]

screening:
  enabled: true
  market_scope: [cn]
  hard_filters:
    exclude_st: true
    pe_ttm_max: {pe_max}
  factor_weights:
    value: 0.7
    liquidity: 0.3
  max_output: 5
"""


BUILTIN_YAML = _yaml("builtin_alpha", description="built-in baseline")


class CustomStrategyStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dsa_custom_strategy_")
        root = Path(self._tmp.name)
        self.builtin_dir = root / "builtin"
        self.custom_dir = root / "custom"
        self.builtin_dir.mkdir()
        self.custom_dir.mkdir()

        os.environ["STRATEGIES_DIR"] = str(self.builtin_dir)
        os.environ["CUSTOM_STRATEGIES_DIR"] = str(self.custom_dir)
        os.environ["SCREENING_DATA_DIR"] = str(root)

        (self.builtin_dir / "builtin_alpha.yaml").write_text(BUILTIN_YAML, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------ CRUD
    def test_create_then_read_and_list(self) -> None:
        entry = custom_strategy_store.create(_yaml("probe_one"))
        self.assertEqual(entry.name, "probe_one")

        read_back = custom_strategy_store.read("probe_one")
        self.assertIn("probe_one", read_back.yaml)

        names = [item.name for item in custom_strategy_store.list_custom()]
        self.assertEqual(names, ["probe_one"])

    def test_duplicate_custom_name_is_rejected(self) -> None:
        custom_strategy_store.create(_yaml("dup_name"))
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.create(_yaml("dup_name", description="second copy"))
        self.assertEqual(ctx.exception.code, "duplicate_strategy_name")
        # Only one file persisted despite the rejected second write.
        self.assertEqual(len(list(self.custom_dir.glob("*.yaml"))), 1)

    def test_invalid_yaml_is_not_persisted(self) -> None:
        bad = _yaml("broken_one").replace("  pe_ttm_max: 20\n", "  bogus_key: 1\n")
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.create(bad)
        self.assertEqual(ctx.exception.code, "invalid_strategy_yaml")
        self.assertEqual(list(self.custom_dir.glob("*.yaml")), [])

    def test_malformed_yaml_is_rejected(self) -> None:
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.create("name: [unclosed")
        self.assertEqual(ctx.exception.code, "invalid_strategy_yaml")
        self.assertEqual(list(self.custom_dir.glob("*.yaml")), [])

    def test_builtin_name_is_protected_on_create(self) -> None:
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.create(_yaml("builtin_alpha"))
        self.assertEqual(ctx.exception.code, "builtin_strategy_protected")

    def test_update_overwrites_existing_custom(self) -> None:
        custom_strategy_store.create(_yaml("editable", pe_max=18))
        updated = custom_strategy_store.update("editable", _yaml("editable", pe_max=12))
        self.assertEqual(updated.name, "editable")
        self.assertIn("pe_ttm_max: 12", updated.yaml)

    def test_update_missing_name_is_not_found(self) -> None:
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.update("missing_one", _yaml("missing_one"))
        self.assertEqual(ctx.exception.code, "strategy_not_found")

    def test_update_builtin_is_protected(self) -> None:
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.update("builtin_alpha", _yaml("builtin_alpha"))
        self.assertEqual(ctx.exception.code, "builtin_strategy_protected")

    def test_update_name_mismatch_is_rejected(self) -> None:
        custom_strategy_store.create(_yaml("mismatch_src"))
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.update("mismatch_src", _yaml("different_name"))
        self.assertEqual(ctx.exception.code, "strategy_name_mismatch")

    def test_delete_custom_then_not_found(self) -> None:
        custom_strategy_store.create(_yaml("to_remove"))
        custom_strategy_store.delete("to_remove")
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.read("to_remove")
        self.assertEqual(ctx.exception.code, "strategy_not_found")

    def test_delete_builtin_is_protected(self) -> None:
        with self.assertRaises(StrategyStoreError) as ctx:
            custom_strategy_store.delete("builtin_alpha")
        self.assertEqual(ctx.exception.code, "builtin_strategy_protected")

    # ------------------------------------------------------------- Security
    def test_invalid_strategy_names_are_rejected(self) -> None:
        for bad_name in ("../evil", "1abc", "Abc", "中文策略", "a", "_lead", "has-dash"):
            with self.assertRaises(StrategyStoreError) as ctx:
                custom_strategy_store.validate_name(bad_name)
            self.assertEqual(ctx.exception.code, "invalid_strategy_name")

    def test_traversal_name_never_writes_outside_custom_dir(self) -> None:
        with self.assertRaises(StrategyStoreError):
            custom_strategy_store.create(_yaml("../escape"))
        self.assertEqual(list(self.custom_dir.glob("*.yaml")), [])

    # ------------------------------------------------------- Merged catalog
    def test_merged_load_overlays_custom_over_builtin(self) -> None:
        # The loader overlays custom YAMLs over built-ins by name. The store
        # write API blocks shadowing a built-in (see protection tests above);
        # this case places the file directly on disk to exercise the loader.
        (self.custom_dir / "builtin_alpha.yaml").write_text(
            _yaml("builtin_alpha", description="custom override"), encoding="utf-8"
        )
        merged = load_all_strategies_merged()
        self.assertIn("builtin_alpha", merged)
        self.assertEqual(merged["builtin_alpha"].description, "custom override")

    def test_list_custom_excludes_builtin(self) -> None:
        custom_strategy_store.create(_yaml("only_custom"))
        names = [item.name for item in custom_strategy_store.list_custom()]
        self.assertEqual(names, ["only_custom"])


if __name__ == "__main__":
    unittest.main()
