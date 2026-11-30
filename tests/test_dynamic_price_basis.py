# -*- coding: utf-8 -*-
"""A4 dynamic 口径：决策价连续、撮合价用原价、缺因子拒绝出结论。"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.core.dynamic_price_basis import (  # noqa: E402
    resolve_dynamic_prices,
    to_ts_code,
)


@dataclass
class Bar:
    date: date
    open: float
    high: float
    low: float
    close: float


def _bars() -> list[Bar]:
    return [
        Bar(date(2026, 1, 5), 10.0, 10.5, 9.5, 10.0),
        Bar(date(2026, 1, 6), 10.0, 10.5, 9.5, 10.0),
    ]


def test_ts_code_conversion() -> None:
    assert to_ts_code("600519") == "600519.SH"
    assert to_ts_code("000001") == "000001.SZ"
    assert to_ts_code("300750") == "300750.SZ"
    assert to_ts_code("600519.SS") == "600519.SH"


def test_none_basis_builds_continuous_decision_prices() -> None:
    factors = {date(2026, 1, 5): 8.0, date(2026, 1, 6): 10.0}
    report = resolve_dynamic_prices(
        _bars(), factors, source_adjustment="none", latest_factor=10.0
    )
    assert report["ok"] is True
    first, second = report["bars"]
    assert first.raw_close == 10.0
    assert first.decision_close == 8.0
    # Ex-dividend day: raw drops, decision series stays continuous.
    assert second.raw_close == 10.0
    assert second.decision_close == 10.0


def test_forward_basis_restores_raw_exchange_prices() -> None:
    # Source bars are qfq (factor 8 / latest 10), so raw close must be 12.5.
    report = resolve_dynamic_prices(
        _bars(),
        {date(2026, 1, 5): 8.0, date(2026, 1, 6): 8.0},
        source_adjustment="forward",
        latest_factor=10.0,
    )
    assert report["ok"] is True
    assert report["bars"][0].raw_close == 12.5
    assert report["bars"][0].decision_close == 10.0


def test_ex_date_switch_keeps_decision_price_continuous() -> None:
    report = resolve_dynamic_prices(
        _bars(),
        {date(2026, 1, 5): 8.0, date(2026, 1, 6): 10.0},
        source_adjustment="forward",
        latest_factor=10.0,
    )
    assert report["ok"] is True
    first, second = report["bars"]
    assert first.raw_close == 12.5
    assert second.raw_close == 10.0
    assert first.decision_close == second.decision_close == 10.0


def test_missing_factor_is_refused() -> None:
    report = resolve_dynamic_prices(
        _bars(),
        {date(2026, 1, 5): 8.0},
        source_adjustment="none",
        latest_factor=10.0,
    )
    assert report["ok"] is False
    assert report["unable_reason"] == "adj_factor_missing"
    assert report["missing_date"] == "2026-01-06"
    assert report["bars"] == []


def test_nonpositive_factor_is_refused() -> None:
    report = resolve_dynamic_prices(
        _bars(),
        {date(2026, 1, 5): 8.0, date(2026, 1, 6): 0.0},
        source_adjustment="none",
        latest_factor=10.0,
    )
    assert report["ok"] is False
    assert report["unable_reason"] == "adj_factor_invalid"


def test_unknown_adjustment_is_refused() -> None:
    report = resolve_dynamic_prices(
        _bars(),
        {date(2026, 1, 5): 8.0, date(2026, 1, 6): 8.0},
        source_adjustment="mixed",
        latest_factor=10.0,
    )
    assert report["ok"] is False
    assert report["unable_reason"] == "unsupported_price_adjustment"
