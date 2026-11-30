# -*- coding: utf-8 -*-
"""A2: sampled look-ahead audit for backtest evidence.

Design is borrowed from tick-stock-panel ``backend/app/backtest/evidence.py``
(truncate / perturb / repeat), rewritten minimally for DSA.  This module is
pure logic: it never writes to the database and never changes a backtest
result.  Only fields that are visible at the analysis cutoff are compared;
forward-return fields are deliberately excluded because DSA evaluates past
advice against subsequent bars by design.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.core.backtest_engine import BacktestEngine

logger = logging.getLogger(__name__)

# Fields that must not depend on bars after the analysis cutoff.
PRE_CUTOFF_FIELDS: tuple[str, ...] = (
    "analysis_date",
    "operation_advice",
    "position_recommendation",
    "direction_expected",
    "engine_version",
    "eval_window_days",
    "start_price",
)
RTOL = 1e-6
ATOL = 1e-7
MAX_SAMPLES = 3
MAX_EXAMPLES = 5

Evaluator = Callable[..., Dict[str, Any]]


@dataclass(frozen=True)
class AuditCase:
    """One sampled analysis with the inputs needed to recompute it."""

    analysis_date: date
    operation_advice: Optional[str]
    start_price: float
    forward_bars: Sequence[Any]
    stop_loss: Optional[float]
    take_profit: Optional[float]
    config: Any
    baseline: Dict[str, Any]


class _PerturbedBar:
    """Read-only view that scales OHLCV of a bar without mutating the ORM row."""

    __slots__ = ("_bar", "_scale", "_date")

    def __init__(self, bar: Any, scale: float) -> None:
        object.__setattr__(self, "_bar", bar)
        object.__setattr__(self, "_scale", scale)
        object.__setattr__(self, "_date", getattr(bar, "date", None))

    @property
    def date(self) -> Any:
        return self._date

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._bar, name)
        if name in {"open", "high", "low", "close", "volume"} and isinstance(
            value, (int, float)
        ) and not isinstance(value, bool):
            return value * self._scale
        return value


def _sample_indices(total: int, max_samples: int = MAX_SAMPLES) -> List[int]:
    if total <= 0:
        return []
    count = min(max_samples, total)
    # Uniform sampling including first and last, mirroring TSP's linspace.
    if count == 1:
        return [0]
    return [round(i * (total - 1) / (count - 1)) for i in range(count)]


def _different(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(
        right, (int, float)
    ) and not isinstance(right, bool):
        left_f, right_f = float(left), float(right)
        if math.isnan(left_f) or math.isnan(right_f):
            # Mirrors numpy.isclose(equal_nan=True): NaN vs NaN is equal.
            return math.isnan(left_f) != math.isnan(right_f)
        return not math.isclose(left_f, right_f, rel_tol=RTOL, abs_tol=ATOL)
    return left != right


def _visible_fields(evaluation: Dict[str, Any]) -> Dict[str, Any]:
    # Keep only fields the engine actually emits: early returns (e.g.
    # insufficient_data) omit some keys, which is not a look-ahead signal.
    return {name: evaluation[name] for name in PRE_CUTOFF_FIELDS if name in evaluation}


def _check(
    kind: str,
    case: AuditCase,
    evaluator: Evaluator,
    baseline_fields: Dict[str, Any],
    cutoff: str,
) -> Dict[str, Any]:
    try:
        if kind == "truncate":
            bars: Sequence[Any] = []
        elif kind == "perturb":
            bars = [
                _PerturbedBar(bar, 1.5 + 0.03 * index)
                for index, bar in enumerate(case.forward_bars)
            ]
        else:  # repeat: identical input, control group for non-determinism
            bars = case.forward_bars

        actual = evaluator(
            operation_advice=case.operation_advice,
            analysis_date=case.analysis_date,
            start_price=case.start_price,
            forward_bars=bars,
            stop_loss=case.stop_loss,
            take_profit=case.take_profit,
            config=case.config,
        )
        observed = _visible_fields(actual)
        differences = 0
        compared = 0
        skipped: List[str] = []
        examples: List[Dict[str, Any]] = []
        for name in PRE_CUTOFF_FIELDS:
            if name not in baseline_fields or name not in observed:
                skipped.append(name)
                continue
            compared += 1
            if _different(baseline_fields[name], observed[name]):
                differences += 1
                if len(examples) < MAX_EXAMPLES:
                    examples.append(
                        {
                            "field": name,
                            "cutoff": cutoff,
                            "baseline": baseline_fields[name],
                            "recomputed": observed[name],
                        }
                    )
        status = "completed"
        error = None
        if kind == "repeat" and differences:
            # Identical input produced different output: non-determinism or
            # hidden state, not evidence of future-data dependence.
            status = "error"
            error = "相同输入重算结果不一致，无法归因于未来数据"
        return {
            "kind": kind,
            "cutoff": cutoff,
            "status": status,
            "error": error,
            "differences": differences,
            "compared_values": compared,
            "skipped_fields": skipped,
            "examples": examples,
        }
    except Exception as exc:  # noqa: BLE001 - an audit error is a report, not a crash
        logger.warning(
            "[LookaheadAudit] %s check failed at %s: %s", kind, cutoff, exc,
            exc_info=True,
        )
        return {
            "kind": kind,
            "cutoff": cutoff,
            "status": "error",
            "error": f"重算未完成（{type(exc).__name__}）",
            "differences": 0,
            "compared_values": 0,
            "examples": [],
        }


def _report(checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    differences = sum(int(check.get("differences") or 0) for check in checks)
    if any(c["kind"] == "repeat" and c["status"] == "error" for c in checks):
        status = "error"
    elif differences:
        status = "failed"
    elif any(c["status"] == "error" for c in checks):
        status = "error"
    elif any(int(c.get("compared_values") or 0) > 0 for c in checks):
        status = "passed"
    else:
        status = "insufficient"
    return {
        "status": status,
        "sampled": True,
        "scope": "analysis_cutoff_fields",
        "compared_fields": list(PRE_CUTOFF_FIELDS),
        "checks": checks,
        "differences": differences,
        "notes": (
            "抽样检查截点前可见字段（truncate / perturb / repeat），"
            "不是全时点无未来数据证明；事后收益字段不参与比较。"
        ),
    }


def audit_lookahead(
    cases: Sequence[AuditCase],
    *,
    evaluator: Optional[Evaluator] = None,
    max_samples: int = MAX_SAMPLES,
    cancel_event: Any = None,
) -> Dict[str, Any]:
    """Run sampled truncate/perturb checks and a repeat control group.

    The audit is strictly read-only and fail-safe: any exception becomes an
    ``error`` status inside the report, never an exception to the caller.
    """
    evaluate = evaluator or BacktestEngine.evaluate_single
    checks: List[Dict[str, Any]] = []
    try:
        indices = _sample_indices(len(cases), max_samples)
        for index in indices:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                return {**_report(checks), "status": "cancelled"}
            case = cases[index]
            cutoff = case.analysis_date.isoformat()
            baseline = _visible_fields(case.baseline)
            for kind in ("truncate", "perturb"):
                checks.append(_check(kind, case, evaluate, baseline, cutoff))

        if any(check.get("differences") for check in checks):
            last = cases[-1]
            checks.append(
                _check(
                    "repeat",
                    last,
                    evaluate,
                    _visible_fields(last.baseline),
                    last.analysis_date.isoformat(),
                )
            )
        return _report(checks)
    except Exception as exc:  # noqa: BLE001 - defensive outer guard
        logger.warning("[LookaheadAudit] failed: %s", exc)
        return {
            "status": "error",
            "sampled": True,
            "scope": "analysis_cutoff_fields",
            "checks": checks,
            "differences": sum(int(c.get("differences") or 0) for c in checks),
            "error": f"{type(exc).__name__}",
        }
