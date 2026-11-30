# -*- coding: utf-8 -*-
"""B1 follow-up: rolling walk-forward validation for the executable engine.

Borrowed design from tick-stock-panel ``backtest/walkforward.py``: rolling
IS/OOS folds, OOS starts the day *after* IS ends (no shared bar), invalid
folds are skipped instead of being counted as zero returns, and IS→OOS
degradation is reported explicitly. Rewritten for DSA's read-only
``PortfolioBacktestService``; no Tivelo code or parameter optimizer is used.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

DEFAULT_GRIDS: Dict[str, List[Dict[str, Any]]] = {
    "buy_and_hold": [{}],
    "ma_cross": [
        {"fast": 5, "slow": 20},
        {"fast": 10, "slow": 30},
        {"fast": 20, "slow": 60},
    ],
}
DEFAULT_OBJECTIVE = "total_return_pct"


@dataclass(frozen=True)
class Fold:
    index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "test_start": self.test_start.isoformat(),
            "test_end": self.test_end.isoformat(),
        }


def generate_folds(
    start: date,
    end: date,
    *,
    train_days: int = 120,
    test_days: int = 40,
    step_days: int = 40,
) -> List[Fold]:
    """Rolling folds. OOS begins one calendar day after the IS end date."""
    if train_days <= 0 or test_days <= 0 or step_days <= 0:
        raise ValueError("train_days / test_days / step_days must be positive")
    folds: List[Fold] = []
    train_start = start
    index = 0
    while True:
        train_end = train_start + timedelta(days=train_days)
        test_start = train_end + timedelta(days=1)
        test_end = test_start + timedelta(days=test_days)
        if test_end > end:
            break
        folds.append(Fold(index, train_start, train_end, test_start, test_end))
        index += 1
        train_start = train_start + timedelta(days=step_days)
    if not folds:
        raise ValueError(
            f"数据区间不足以切出一折（需 train+test={train_days + test_days} 天，"
            f"实有 {(end - start).days} 天）"
        )
    return folds


def _norm(value: Optional[float], direction: str) -> Optional[float]:
    if value is None:
        return None
    return -float(value) if direction == "min" else float(value)


def aggregate_oos(
    records: Sequence[Dict[str, Any]],
    *,
    objective: str = DEFAULT_OBJECTIVE,
    direction: str = "max",
) -> Dict[str, Any]:
    """Aggregate *valid* folds only; never treat a skipped fold as zero."""
    if not records:
        return {
            "n_folds": 0,
            "compounded_oos_return_pct": 0.0,
            "avg_is_objective": None,
            "avg_oos_objective": None,
            "degradation": None,
            "consistency": 0.0,
            "oos_equity_curve": [],
        }

    equity = 1.0
    curve: List[Dict[str, Any]] = []
    positives = 0
    is_values: List[float] = []
    oos_values: List[float] = []
    for record in records:
        stats = record.get("oos_stats") or {}
        total_return = float(stats.get("total_return_pct") or 0.0)
        equity *= 1.0 + total_return / 100.0
        if total_return > 0:
            positives += 1
        fold_info = record.get("fold") if isinstance(record.get("fold"), dict) else record
        curve.append(
            {
                "fold": fold_info.get("index"),
                "date": fold_info.get("test_end"),
                "value": round(equity, 6),
            }
        )
        if record.get("is_score") is not None:
            is_values.append(float(record["is_score"]))
        if record.get("oos_objective") is not None:
            oos_values.append(float(record["oos_objective"]))

    avg_is = sum(is_values) / len(is_values) if is_values else None
    avg_oos = sum(oos_values) / len(oos_values) if oos_values else None
    norm_is, norm_oos = _norm(avg_is, direction), _norm(avg_oos, direction)
    degradation = (
        round(norm_is - norm_oos, 6)
        if norm_is is not None and norm_oos is not None
        else None
    )
    return {
        "n_folds": len(records),
        "compounded_oos_return_pct": round((equity - 1.0) * 100.0, 6),
        "avg_is_objective": round(avg_is, 6) if avg_is is not None else None,
        "avg_oos_objective": round(avg_oos, 6) if avg_oos is not None else None,
        "degradation": degradation,
        "consistency": round(positives / len(records), 6),
        "oos_equity_curve": curve,
        "objective": objective,
        "direction": direction,
    }


def expand_param_grid(
    strategy: str, grid: Optional[Dict[str, Sequence[Any]]] = None
) -> List[Dict[str, Any]]:
    if strategy == "buy_and_hold":
        return [{}]
    if strategy != "ma_cross":
        raise ValueError(f"unsupported strategy for walk-forward: {strategy!r}")
    if not grid:
        return list(DEFAULT_GRIDS[strategy])
    fast_values = list(grid.get("fast") or [5])
    slow_values = list(grid.get("slow") or [20, 30, 60])
    return [{"fast": fast, "slow": slow} for fast in fast_values for slow in slow_values]


def run_walkforward(
    service: Any,
    *,
    code: str,
    start_date: date,
    end_date: date,
    strategy: str = "ma_cross",
    train_days: int = 120,
    test_days: int = 40,
    step_days: int = 40,
    param_grid: Optional[Dict[str, Sequence[Any]]] = None,
    base_config: Optional[Dict[str, Any]] = None,
    objective: str = DEFAULT_OBJECTIVE,
    direction: str = "max",
    min_trades_oos: int = 1,
) -> Dict[str, Any]:
    """Run IS parameter selection + OOS verification for every fold."""
    folds = generate_folds(
        start_date,
        end_date,
        train_days=train_days,
        test_days=test_days,
        step_days=step_days,
    )
    combos = expand_param_grid(strategy, param_grid)
    base = dict(base_config or {})
    valid: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    def score(result: Dict[str, Any]) -> Optional[float]:
        if not result.get("able"):
            return None
        summary = result.get("summary") or {}
        value = summary.get(objective)
        return float(value) if value is not None else None

    for fold in folds:
        record: Dict[str, Any] = {"fold": fold.to_dict()}
        best_params: Optional[Dict[str, Any]] = None
        best_score: Optional[float] = None
        for params in combos:
            is_result = service.run_from_db(
                code=code,
                start_date=fold.train_start,
                end_date=fold.train_end,
                strategy=strategy,
                config={**base, **params},
                warmup_bars=int(params.get("slow") or 20) + 5,
            )
            value = score(is_result)
            if value is None:
                continue
            if best_score is None or _norm(value, direction) > _norm(best_score, direction):
                best_score, best_params = value, dict(params)
        if best_params is None:
            skipped.append({**record, "reason": "训练区间未选出有效参数"})
            continue

        oos_result = service.run_from_db(
            code=code,
            start_date=fold.test_start,
            end_date=fold.test_end,
            strategy=strategy,
            config={**base, **best_params},
            warmup_bars=int(best_params.get("slow") or 20) + 5,
        )
        oos_score = score(oos_result)
        if oos_score is None:
            skipped.append(
                {**record, "best_params": best_params, "reason": "OOS 区间无法出结论"}
            )
            continue
        n_trades = len(oos_result.get("trades") or [])
        if n_trades < min_trades_oos:
            skipped.append(
                {**record, "best_params": best_params,
                 "reason": f"OOS 交易数不足（{n_trades} < {min_trades_oos}）"}
            )
            continue
        valid.append(
            {
                **record,
                "best_params": best_params,
                "is_score": best_score,
                "oos_objective": oos_score,
                "oos_stats": oos_result.get("summary") or {},
                "n_trades": n_trades,
            }
        )

    return {
        "code": code,
        "strategy": strategy,
        "objective": objective,
        "direction": direction,
        "n_planned_folds": len(folds),
        "n_folds": len(valid),
        "n_skipped": len(skipped),
        "folds": valid,
        "skipped": skipped,
        "summary": aggregate_oos(valid, objective=objective, direction=direction),
        "limitations": [
            "walk-forward 的 IS 只做小网格选参，不等同于全参数空间优化；"
            "OOS 复利基于各折独立区间，未计连续持仓与资金曲线拼接误差。",
            "无效折被明确跳过，不按 0 收益混入聚合；结果不构成未来收益承诺。",
        ],
    }
