# -*- coding: utf-8 -*-
"""P0: the deployed budget must cover the real fundamental stage cost."""
from pathlib import Path

from dotenv import dotenv_values

from src.config import Config, setup_env

APP_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = APP_ROOT / ".env"


def test_deployed_env_has_explicit_fundamental_budget() -> None:
    values = dotenv_values(ENV_PATH)
    assert float(values.get("FUNDAMENTAL_STAGE_TIMEOUT_SECONDS") or 0) >= 30
    assert float(values.get("FUNDAMENTAL_FETCH_TIMEOUT_SECONDS") or 0) >= 25


def test_loaded_config_uses_fundamental_budget_and_cache(monkeypatch) -> None:
    monkeypatch.delenv("FUNDAMENTAL_STAGE_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("FUNDAMENTAL_FETCH_TIMEOUT_SECONDS", raising=False)
    setup_env(override=False)
    config = Config._load_from_env()
    assert config.fundamental_stage_timeout_seconds >= 30
    assert config.fundamental_fetch_timeout_seconds >= 25
    assert config.fundamental_cache_ttl_seconds > 0
