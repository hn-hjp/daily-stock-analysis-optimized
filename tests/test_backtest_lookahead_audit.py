# -*- coding: utf-8 -*-
"""A2 抽样前视审计：truncate / perturb / repeat 状态机与容差。"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.core.backtest_engine import BacktestEngine, EvaluationConfig  # noqa: E402
from src.core.backtest_lookahead_audit import (  # noqa: E402
    AuditCase,
    PRE_CUTOFF_FIELDS,
    _sample_indices,
    audit_lookahead,
)


@dataclass
class Bar:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    price_adjustment: str = "none"


def _bars(start: date, count: int) -> list[Bar]:
    return [
        Bar(
            date=start + timedelta(days=i),
            open=10.0,
            high=10.5 + i,
            low=9.5,
            close=10.2 + i,
            volume=1000,
        )
        for i in range(count)
    ]


def _case() -> AuditCase:
    analysis_date = date(2026, 11, 1)
    configs = EvaluationConfig(eval_window_days=2)
    bars = _bars(analysis_date, 3)
    baseline = BacktestEngine.evaluate_single(
        operation_advice="买入",
        analysis_date=analysis_date,
        start_price=10.0,
        forward_bars=bars,
        stop_loss=None,
        take_profit=None,
        config=configs,
    )
    return AuditCase(
        analysis_date=analysis_date,
        operation_advice="买入",
        start_price=10.0,
        forward_bars=bars,
        stop_loss=None,
        take_profit=None,
        config=configs,
        baseline=baseline,
    )


def test_sample_indices_are_uniform_and_capped() -> None:
    assert _sample_indices(0) == []
    assert _sample_indices(1) == [0]
    assert _sample_indices(10) == [0, 4, 9]
    assert _sample_indices(10, max_samples=2) == [0, 9]


def test_default_evaluator_passes() -> None:
    report = audit_lookahead([_case()])
    assert report["status"] == "passed"
    assert report["sampled"] is True
    assert [c["kind"] for c in report["checks"]] == ["truncate", "perturb"]
    assert all(c["differences"] == 0 for c in report["checks"])
    assert set(report["compared_fields"]) == set(PRE_CUTOFF_FIELDS)


def test_evaluator_using_future_bars_fails_and_adds_repeat_control() -> None:
    def future_dependent(**kwargs: Any) -> Dict[str, Any]:
        bars = kwargs["forward_bars"]
        direction = "long" if bars and float(bars[-1].close) > 10.0 else "cash"
        return {
            "analysis_date": kwargs["analysis_date"],
            "operation_advice": kwargs["operation_advice"],
            "position_recommendation": direction,
            "direction_expected": direction,
            "engine_version": kwargs["config"].engine_version,
            "eval_window_days": kwargs["config"].eval_window_days,
            "start_price": kwargs["start_price"],
        }

    case = _case()
    case = AuditCase(
        **{**case.__dict__, "baseline": future_dependent(
            operation_advice=case.operation_advice,
            analysis_date=case.analysis_date,
            start_price=case.start_price,
            forward_bars=case.forward_bars,
            stop_loss=None,
            take_profit=None,
            config=case.config,
        )}
    )
    report = audit_lookahead([case], evaluator=future_dependent)
    assert report["status"] == "failed"
    kinds = [c["kind"] for c in report["checks"]]
    assert kinds == ["truncate", "perturb", "repeat"]
    assert report["checks"][0]["differences"] > 0
    assert report["checks"][0]["examples"][0]["field"] in {
        "position_recommendation", "direction_expected"
    }


def test_nondeterministic_evaluator_is_error() -> None:
    counter = [0]

    def flaky(**kwargs: Any) -> Dict[str, Any]:
        counter[0] += 1
        direction = "long" if counter[0] % 2 else "cash"
        return {
            "analysis_date": kwargs["analysis_date"],
            "operation_advice": kwargs["operation_advice"],
            "position_recommendation": direction,
            "direction_expected": direction,
            "engine_version": kwargs["config"].engine_version,
            "eval_window_days": kwargs["config"].eval_window_days,
            "start_price": kwargs["start_price"],
        }

    case = _case()
    report = audit_lookahead([case], evaluator=flaky)
    assert report["status"] == "error"
    assert report["checks"][-1]["kind"] == "repeat"
    assert report["checks"][-1]["differences"] > 0


def test_empty_cases_are_insufficient() -> None:
    report = audit_lookahead([])
    assert report["status"] == "insufficient"
    assert report["checks"] == []


def test_cancel_event_short_circuits() -> None:
    class Cancel:
        @staticmethod
        def is_set() -> bool:
            return True

    report = audit_lookahead([_case()], cancel_event=Cancel())
    assert report["status"] == "cancelled"
