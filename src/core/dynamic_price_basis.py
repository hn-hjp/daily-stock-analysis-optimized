# -*- coding: utf-8 -*-
"""A4: dynamic price basis — continuous decision prices, exchange-price fills.

Borrowed design from tick-stock-panel ``price_basis.py`` and its
``cn_ex_rights`` tolerance discipline, reimplemented minimally for DSA.
Tushare ``adj_factor`` is a cumulative (backward) factor:

    qfq = raw * factor_at_date / factor_latest
    raw = qfq * factor_latest / factor_at_date

``dynamic`` therefore keeps a continuous qfq series for decisions while
restoring raw exchange prices for order fills and cash accounting. Missing or
invalid factors are fail-closed: no conclusion is produced.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

RAW_FIELDS = ("open", "high", "low", "close")
DECISION_FIELDS = tuple(f"decision_{name}" for name in RAW_FIELDS)
RAW_PREFIXED_FIELDS = tuple(f"raw_{name}" for name in RAW_FIELDS)


@dataclass(frozen=True)
class DynamicPriceBar:
    date: date
    factor: float
    raw_open: float
    raw_high: float
    raw_low: float
    raw_close: float
    decision_open: float
    decision_high: float
    decision_low: float
    decision_close: float

    def as_dict(self) -> Dict[str, Any]:
        return {
            "date": self.date,
            "factor": self.factor,
            **{name: getattr(self, name) for name in RAW_PREFIXED_FIELDS + DECISION_FIELDS},
        }


def to_ts_code(code: str) -> str:
    """Convert a plain A-share code to Tushare ``ts_code``."""
    raw = (code or "").strip().upper()
    if "." in raw:
        base, _, suffix = raw.partition(".")
        return f"{base}.{ 'SH' if suffix in ('SS', 'SH') else suffix }"
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 6:
        raise ValueError(f"invalid A-share code: {code!r}")
    if digits[0] in ("6", "5", "9"):
        return f"{digits}.SH"
    if digits[0] in ("0", "3", "2"):
        return f"{digits}.SZ"
    if digits[0] in ("4", "8"):
        return f"{digits}.BJ"
    raise ValueError(f"unsupported A-share code prefix: {code!r}")


def _positive(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
    )


def resolve_dynamic_prices(
    bars: Sequence[Any],
    factors: Mapping[date, float],
    *,
    source_adjustment: Optional[str],
    latest_factor: Optional[float] = None,
) -> Dict[str, Any]:
    """Build raw + decision price series, or refuse with a machine-readable reason."""
    basis = (source_adjustment or "unknown").strip().lower()
    if basis not in {"none", "forward", "qfq", "backward", "hfq"}:
        return {
            "ok": False,
            "unable_reason": "unsupported_price_adjustment",
            "price_basis": "dynamic",
            "bars": [],
        }

    usable = {day: float(value) for day, value in factors.items() if _positive(value)}
    if len(usable) != len(factors):
        return {
            "ok": False,
            "unable_reason": "adj_factor_invalid",
            "price_basis": "dynamic",
            "bars": [],
        }
    if not usable:
        return {
            "ok": False,
            "unable_reason": "adj_factor_missing",
            "price_basis": "dynamic",
            "bars": [],
        }

    reference = float(latest_factor) if latest_factor is not None else max(usable.values())
    if not _positive(reference):
        return {
            "ok": False,
            "unable_reason": "adj_factor_invalid",
            "price_basis": "dynamic",
            "bars": [],
        }

    resolved: list[DynamicPriceBar] = []
    for bar in bars:
        bar_date = getattr(bar, "date", None)
        if not isinstance(bar_date, date):
            return {
                "ok": False,
                "unable_reason": "adj_factor_missing",
                "price_basis": "dynamic",
                "bars": [],
            }
        factor = usable.get(bar_date)
        if factor is None:
            return {
                "ok": False,
                "unable_reason": "adj_factor_missing",
                "price_basis": "dynamic",
                "missing_date": bar_date.isoformat(),
                "bars": [],
            }
        prices: Dict[str, float] = {}
        for name in RAW_FIELDS:
            value = getattr(bar, name, None)
            if not _positive(value):
                return {
                    "ok": False,
                    "unable_reason": "invalid_bar_price",
                    "price_basis": "dynamic",
                    "bars": [],
                }
            value = float(value)
            if basis in ("none",):
                raw = value
            elif basis in ("forward", "qfq"):
                raw = value * reference / factor
            else:  # backward / hfq
                raw = value / factor
            decision = raw * factor / reference
            prices[f"raw_{name}"] = raw
            prices[f"decision_{name}"] = decision

        resolved.append(
            DynamicPriceBar(
                date=bar_date,
                factor=factor,
                **{name: prices[name] for name in RAW_PREFIXED_FIELDS + DECISION_FIELDS},
            )
        )

    return {
        "ok": True,
        "price_basis": "dynamic",
        "source_adjustment": basis,
        "reference_factor": reference,
        "bars": resolved,
        "limitations": [
            "dynamic 口径仅按当日累计因子重建决策价与原价，未实现分红方案逐笔重建；"
            "因子缺失或非正时拒绝出结论。",
        ],
    }
