# -*- coding: utf-8 -*-
"""B1 follow-up: post-publication guardian for the executable backtest.

Borrowed design from tick-stock-panel ``backtest/guardian.py``: verification
runs only on data published *after* a baseline, and the result is never fed
back into parameter weights or the live portfolio. Rewritten as a pure read
function for DSA; persistence lives in the service layer.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

WATCHED_METRICS = (
    "total_return_pct",
    "sharpe_ratio",
    "max_drawdown_pct",
    "closed_trade_win_rate_pct",
)


@dataclass(frozen=True)
class BaselineSnapshot:
    code: str
    strategy: str
    params: Dict[str, Any]
    metrics: Dict[str, Any]
    data_sha256: Optional[str]
    published_at: Optional[datetime] = None
    bar_count: Optional[int] = None

    def fingerprint(self) -> str:
        payload = {
            "code": self.code,
            "strategy": self.strategy,
            "params": self.params,
            "metrics": self.metrics,
            "data_sha256": self.data_sha256,
            "bar_count": self.bar_count,
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _number(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def verify_baseline(
    baseline: BaselineSnapshot,
    *,
    current_metrics: Dict[str, Any],
    current_data_sha256: Optional[str],
    current_bar_count: Optional[int] = None,
    baseline_bar_count: Optional[int] = None,
    tolerance_pct: float = 1.0,
) -> Dict[str, Any]:
    """Read-only post-publication check. Returns alerts; never mutates inputs."""
    alerts: List[str] = []
    data_changed = current_data_sha256 != baseline.data_sha256
    if data_changed:
        alerts.append("发布基线后的行情快照已变化，需在新增数据上复验")

    drift: Dict[str, Any] = {}
    for name in WATCHED_METRICS:
        old = _number(baseline.metrics.get(name))
        new = _number(current_metrics.get(name))
        if old is None or new is None:
            continue
        difference = round(new - old, 6)
        drift[name] = {
            "baseline": old,
            "current": new,
            "difference": difference,
        }
        if abs(difference) > tolerance_pct:
            alerts.append(f"{name} 相对基线漂移 {difference:+.4f}，超过容差 {tolerance_pct}")

    if current_bar_count is not None and baseline_bar_count is not None:
        if current_bar_count < baseline_bar_count:
            alerts.append("复验区间行情根数少于基线，可能缺数据")

    return {
        "ok": True,
        "code": baseline.code,
        "strategy": baseline.strategy,
        "baseline_fingerprint": baseline.fingerprint(),
        "data_changed": data_changed,
        "data_sha256": current_data_sha256,
        "drift": drift,
        "alerts": alerts,
        "status": "alert" if alerts else "stable",
        # Explicit contract: guardian output is advisory only.
        "feedback_to_weights": False,
        "limitations": [
            "守护只在发布基线后的新数据上复验，结果只读输出告警，"
            "绝不反馈进取参加权或自动改仓。",
        ],
    }
