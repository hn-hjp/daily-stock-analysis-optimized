# -*- coding: utf-8 -*-
"""Batch 1 / A3: strategy import must never fail silently.

Borrowed design from tick-stock-panel ``definitions.smoke_definition``.
Verifies both the load-error receipt and the read-only validate endpoint
helper, while asserting the existing loader contract is unchanged.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.services.screening.strategy import (
    get_strategy_load_errors,
    load_all_strategies,
    load_strategy,
    validate_strategy_text,
)

VALID_YAML = """name: probe_low_pe
display_name: Probe Low PE
description: unit test strategy
version: "1.0"
category: value
tags: [value, probe]

screening:
  enabled: true
  market_scope: [cn]
  hard_filters:
    exclude_st: true
    pe_ttm_max: 20
  factor_weights:
    value: 0.7
    liquidity: 0.3
  max_output: 5
"""

BAD_KEY_YAML = VALID_YAML.replace("  max_output: 5\n", "  max_output: 5\n  bogus_key: 1\n")
DISABLED_YAML = VALID_YAML.replace("enabled: true", "enabled: false")
UNKNOWN_FACTOR_YAML = VALID_YAML.replace("value: 0.7", "value: 0.7\n    made_up_factor: 0.1")


class _TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dsa_strategy_validation_")
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class LoadErrorReceiptTestCase(_TempDirCase):
    def test_illegal_key_is_skipped_and_reported(self) -> None:
        (self.dir / "bad.yaml").write_text(BAD_KEY_YAML, encoding="utf-8")
        (self.dir / "good.yaml").write_text(VALID_YAML, encoding="utf-8")

        loaded = load_all_strategies(self.dir)
        self.assertEqual(list(loaded), ["probe_low_pe"])

        errors = get_strategy_load_errors(self.dir)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["file"], "bad.yaml")
        self.assertEqual(errors[0]["code"], "S001")
        self.assertIn("bogus_key", errors[0]["message"])

    def test_disabled_strategy_is_not_an_error(self) -> None:
        (self.dir / "off.yaml").write_text(DISABLED_YAML, encoding="utf-8")
        self.assertEqual(load_all_strategies(self.dir), {})
        self.assertEqual(get_strategy_load_errors(self.dir), [])

    def test_errors_refresh_without_restart(self) -> None:
        (self.dir / "bad.yaml").write_text(BAD_KEY_YAML, encoding="utf-8")
        self.assertEqual(len(get_strategy_load_errors(self.dir)), 1)
        (self.dir / "bad.yaml").write_text(
            VALID_YAML.replace("probe_low_pe", "probe_fixed"), encoding="utf-8"
        )
        self.assertEqual(get_strategy_load_errors(self.dir), [])
        self.assertEqual(list(load_all_strategies(self.dir)), ["probe_fixed"])

    def test_empty_and_missing_directory_are_safe(self) -> None:
        self.assertEqual(load_all_strategies(self.dir), {})
        self.assertEqual(get_strategy_load_errors(self.dir), [])
        missing = self.dir / "does-not-exist"
        self.assertEqual(load_all_strategies(missing), {})
        self.assertEqual(get_strategy_load_errors(missing), [])


class ValidateStrategyTextTestCase(_TempDirCase):
    def test_valid_yaml_returns_parsed_fields(self) -> None:
        result = validate_strategy_text(VALID_YAML, strategies_dir=self.dir)
        self.assertTrue(result["ok"])
        self.assertEqual(result["issues"], [])
        parsed = result["strategy"]
        self.assertEqual(parsed["name"], "probe_low_pe")
        self.assertEqual(parsed["category"], "value")
        self.assertTrue(parsed["enabled"])
        self.assertEqual(parsed["market_scope"], ["cn"])
        self.assertEqual(parsed["hard_filters"]["pe_ttm_max"], 20)
        self.assertEqual(parsed["factor_weights"]["value"], 0.7)

    def test_illegal_key_returns_explicit_failure(self) -> None:
        result = validate_strategy_text(BAD_KEY_YAML, strategies_dir=self.dir)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["strategy"])
        self.assertEqual(result["issues"][0]["code"], "V001")
        self.assertIn("bogus_key", result["issues"][0]["message"])

    def test_malformed_yaml_returns_parse_error(self) -> None:
        result = validate_strategy_text("name: [unclosed", strategies_dir=self.dir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["code"], "Y001")

    def test_non_mapping_yaml_is_rejected(self) -> None:
        result = validate_strategy_text("- just\n- a\n- list\n", strategies_dir=self.dir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["code"], "V001")

    def test_unknown_factor_is_a_warning_not_a_failure(self) -> None:
        result = validate_strategy_text(UNKNOWN_FACTOR_YAML, strategies_dir=self.dir)
        self.assertTrue(result["ok"])
        codes = [i["code"] for i in result["issues"]]
        self.assertIn("W001", codes)
        self.assertTrue(any("made_up_factor" in i["message"] for i in result["issues"]))

    def test_disabled_and_duplicate_name_are_warnings(self) -> None:
        (self.dir / "probe_low_pe.yaml").write_text(VALID_YAML, encoding="utf-8")
        result = validate_strategy_text(DISABLED_YAML, strategies_dir=self.dir)
        self.assertTrue(result["ok"])
        codes = [i["code"] for i in result["issues"]]
        self.assertIn("W003", codes)
        self.assertIn("W004", codes)

    def test_validation_does_not_write_any_file(self) -> None:
        validate_strategy_text(VALID_YAML, strategies_dir=self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_existing_builtin_strategy_still_loads(self) -> None:
        builtin = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "services"
            / "screening"
            / "strategies"
            / "dual_low.yaml"
        )
        strategy = load_strategy(builtin)
        self.assertEqual(strategy.name, "dual_low")
        self.assertTrue(strategy.screening.enabled)


if __name__ == "__main__":
    unittest.main()
