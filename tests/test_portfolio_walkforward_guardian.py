# -*- coding: utf-8 -*-
"""B1 后续：walk-forward 前视隔离与守护只读契约。"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.core.portfolio_guardian import BaselineSnapshot, verify_baseline  # noqa: E402
from src.core.portfolio_walkforward import (  # noqa: E402
    aggregate_oos,
    expand_param_grid,
    generate_folds,
    run_walkforward,
)


class FakeService:
    def __init__(self) -> None:
        self.calls: list[Dict[str, Any]] = []

    def run_from_db(
        self,
        *,
        code: str,
        start_date: date,
        end_date: date,
        strategy: str,
        config: Dict[str, Any],
        warmup_bars: int = 0,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "start": start_date,
                "end": end_date,
                "params": dict(config),
            }
        )
        score = 10.0 if config.get("fast") == 10 else 1.0
        if end_date.month == 3:  # one OOS segment refuses to conclude
            return {"able": False, "summary": None, "trades": []}
        return {
            "able": True,
            "summary": {"total_return_pct": score},
            "trades": [{"side": "buy"}],
        }


def test_folds_start_oos_one_day_after_training_end() -> None:
    folds = generate_folds(
        date(2026, 1, 1), date(2026, 6, 30), train_days=60, test_days=30, step_days=30
    )
    assert len(folds) == 3
    assert folds[0].test_start == folds[0].train_end + timedelta(days=1)
    assert folds[0].test_end == date(2026, 4, 2)
    assert folds[1].test_start == folds[1].train_end + timedelta(days=1)


def test_too_short_range_raises() -> None:
    try:
        generate_folds(
            date(2026, 1, 1), date(2026, 1, 10), train_days=60, test_days=30
        )
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_expand_param_grid() -> None:
    assert expand_param_grid("buy_and_hold") == [{}]
    combos = expand_param_grid("ma_cross", {"fast": [5, 10], "slow": [20]})
    assert combos == [{"fast": 5, "slow": 20}, {"fast": 10, "slow": 20}]


def test_aggregate_oos_ignores_invalid_folds() -> None:
    records = [
        {"index": 0, "test_end": "2026-03-31", "is_score": 10.0,
         "oos_objective": 6.0, "oos_stats": {"total_return_pct": 6.0}},
        {"index": 1, "test_end": "2026-04-30", "is_score": 8.0,
         "oos_objective": 2.0, "oos_stats": {"total_return_pct": -4.0}},
    ]
    summary = aggregate_oos(records)
    assert summary["n_folds"] == 2
    assert summary["degradation"] == 5.0
    assert summary["consistency"] == 0.5
    assert summary["compounded_oos_return_pct"] == 1.76
    assert aggregate_oos([])["n_folds"] == 0
    nested = [{"fold": {"index": 7, "test_end": "2026-05-09"},
               "is_score": 1.0, "oos_objective": 2.0,
               "oos_stats": {"total_return_pct": 2.0}}]
    curve = aggregate_oos(nested)["oos_equity_curve"][0]
    assert curve["fold"] == 7 and curve["date"] == "2026-05-09"


def test_walkforward_selects_best_params_and_skips_bad_folds() -> None:
    service = FakeService()
    result = run_walkforward(
        service,
        code="600519",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 30),
        strategy="ma_cross",
        train_days=60,
        test_days=30,
        step_days=30,
        param_grid={"fast": [5, 10], "slow": [20]},
    )
    assert result["n_planned_folds"] == 3
    assert result["n_folds"] == 2
    assert result["n_skipped"] == 1
    assert result["folds"][0]["best_params"] == {"fast": 10, "slow": 20}
    oos_calls = [c for c in service.calls if c["start"].month == 4]
    assert oos_calls and all(c["params"]["fast"] == 10 for c in oos_calls)


def test_warmup_bars_do_not_generate_oos_signals(monkeypatch) -> None:
    from src.core.portfolio_backtest import PortfolioBacktestEngine, PortfolioBar
    from src.services.portfolio_backtest_service import PortfolioBacktestService

    bars = [
        PortfolioBar(
            date=date(2026, 1, 1) + timedelta(days=i),
            open=10.0, high=10.5, low=9.5, close=10.0 + (i % 7) * 0.5,
            price_adjustment="none",
        )
        for i in range(40)
    ]
    service = PortfolioBacktestService.__new__(PortfolioBacktestService)
    service.db = object()
    service.load_bars = lambda *args, **kwargs: bars  # type: ignore[method-assign]
    captured: Dict[str, Any] = {}

    def fake_run(self, *, bars, signals, code, market) -> Dict[str, Any]:
        captured["signals"] = signals
        return {"able": True, "summary": {}, "trades": [], "equity_curve": []}

    monkeypatch.setattr(PortfolioBacktestEngine, "run", fake_run)
    start = date(2026, 2, 1)
    service.run_from_db(
        code="600519",
        start_date=start,
        end_date=date(2026, 2, 20),
        strategy="ma_cross",
        config={"fast": 2, "slow": 3},
        warmup_bars=10,
    )
    assert captured["signals"]
    assert all(day >= start for day in captured["signals"])


def test_guardian_fingerprint_is_stable_and_read_only() -> None:
    baseline = BaselineSnapshot(
        code="600519",
        strategy="ma_cross",
        params={"fast": 10, "slow": 20},
        metrics={"total_return_pct": 10.0, "sharpe_ratio": 1.0},
        data_sha256="old",
    )
    stable = verify_baseline(
        baseline,
        current_metrics={"total_return_pct": 10.0, "sharpe_ratio": 1.0},
        current_data_sha256="old",
    )
    assert stable["status"] == "stable"
    assert stable["alerts"] == []
    assert stable["feedback_to_weights"] is False
    assert baseline.metrics["total_return_pct"] == 10.0

    alert = verify_baseline(
        baseline,
        current_metrics={"total_return_pct": 2.0, "sharpe_ratio": 1.0},
        current_data_sha256="new",
    )
    assert alert["status"] == "alert"
    assert alert["data_changed"] is True
    assert any("total_return_pct" in item for item in alert["alerts"])
    assert alert["baseline_fingerprint"] == stable["baseline_fingerprint"]
