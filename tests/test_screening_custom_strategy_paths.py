# -*- coding: utf-8 -*-
"""Regression coverage for custom screening strategy directory alignment."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import Config
from src.services import screening_service
from src.services.screening.config import Config as ScreeningPipelineConfig
from src.services.screening.strategy import load_all_strategies_merged


class CustomStrategyDirectoryAlignmentTest(unittest.TestCase):
    def test_screening_runtime_uses_dsa_data_custom_strategy_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            config = Config(database_path=str(data_dir / "stock_analysis.db"))

            with patch.dict(
                os.environ,
                {"CUSTOM_STRATEGIES_DIR": "", "SCREENING_DATA_DIR": ""},
                clear=False,
            ):
                env = screening_service._build_screening_runtime_env(config)

                self.assertEqual(
                    Path(env["CUSTOM_STRATEGIES_DIR"]),
                    data_dir / "custom_strategies",
                )

    def test_runtime_env_exposes_same_custom_strategy_catalog_to_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            custom_dir = data_dir / "custom_strategies"
            custom_dir.mkdir(parents=True)
            (custom_dir / "sample.yaml").write_text(
                "\n".join(
                    [
                        "name: sample_custom",
                        "display_name: Sample",
                        "screening:",
                        "  enabled: true",
                        "  market_scope: [cn]",
                    ]
                ),
                encoding="utf-8",
            )
            config = Config(database_path=str(data_dir / "stock_analysis.db"))

            with patch.dict(
                os.environ,
                {"CUSTOM_STRATEGIES_DIR": "", "SCREENING_DATA_DIR": ""},
                clear=False,
            ):
                with screening_service._screening_runtime_env(config):
                    pipeline_config = ScreeningPipelineConfig.from_env()
                    strategies = load_all_strategies_merged(
                        pipeline_config.strategies_dir,
                        pipeline_config.custom_strategies_dir,
                    )

            self.assertIn("sample_custom", strategies)


if __name__ == "__main__":
    unittest.main()
