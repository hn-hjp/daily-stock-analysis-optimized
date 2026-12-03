# -*- coding: utf-8 -*-
"""B1: independent, executable strategy backtest (long-only, A-share rules).

Design borrowed from tick-stock-panel ``tivelo-backtest`` CashEquityAccount and
``backend/app/price_limits.py`` (documented rule list only; **no Tivelo code is
copied** — PolyForm Noncommercial). DSA already has a full portfolio ledger in
``storage.py``; this module reuses its *shape* (trade fields, FIFO lots) while
remaining a pure, DB-agnostic function that never writes anything.

Hard rules enforced here
------------------------
1. Decision/trade separation: a signal produced at day D close may only fill
   at day D+1 open. This is both T+1 and the primary look-ahead guard.
2. T+1 for sells: a position bought on day D cannot be sold before day D+1.
3. Limit-up buy / limit-down sell are refused (never silently filled).
4. Slippage is rounded in the *adverse* direction to the minimum tick.
5. Insufficient cash refuses the order instead of silently shrinking it.
6. Buys are whole lots; all cash/fee/PnL use the raw (unadjusted) price.
7. Mixed adjustment windows are fail-closed (no conclusion at all).

Not implemented (declared as limitations): dividends/splits, suspensions,
call auction, intraday fills, borrowing/shorting, exchange fee schedules by
board, and walk-forward evaluation.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.core import price_adjustment as pa

ENGINE_NAME = "portfolio_backtest_v2"

LIMITATIONS = (
    "本引擎只做「收盘决策、次日开盘成交」的长仓日线撮合，未实现分红送股、停牌、"
    "集合竞价、盘中止盈止损与融券做空。",
    "费用为可切换的简化模型（默认 cn_2023：佣金 0.025%+5 元最低、卖出印花税 "
    "0.05%、过户费 0.001%），未按券商与历史生效日期逐一区分；"
    "涨跌停按单一比例与前收盘推算，未按历史生效日期切换。",
    "输入必须是单一复权口径的原始价格序列；本引擎不自行复权，混合口径直接拒绝出结论。"
    "止损/止盈/最长持有按收盘触发、次日开盘成交，无法消除跳空缺口；结果不代表实盘可执行收益。",
)


@dataclass(frozen=True)
class PortfolioBar:
    date: date
    open: float
    high: float
    low: float
    close: float
    prev_close: Optional[float] = None
    price_adjustment: Optional[str] = None
    source_batch_id: Optional[str] = None
    # A4 dynamic basis: continuous qfq series for decisions, raw OHLC for fills.
    decision_close: Optional[float] = None


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 100_000.0
    # cn_2023 profile: 万2.5 佣金 + 5 元最低、卖出印花税 0.05%（2023-08-28 起）、
    # 过户费 0.001%。更早的年份可用 cost_profile="cn_conservative"（印花税 0.1%）。
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    lot_size: int = 100
    tick_size: float = 0.01
    slippage_ticks: int = 1
    limit_pct: float = 0.10
    allow_limit_up_buy: bool = False
    allow_limit_down_sell: bool = False
    t_plus_1: bool = True
    # Close-based risk exits: decision at day D close, fill at D+1 open.
    # Percent values (8.0 = 8%); 0 disables the rule.
    stop_loss_pct: float = 0.0
    take_profit_pct: float = 0.0
    max_holding_days: int = 0

    @classmethod
    def from_dict(cls, values: Optional[Dict[str, Any]] = None) -> "BacktestConfig":
        payload = dict(values or {})
        allowed = set(cls.__dataclass_fields__.keys())
        return cls(**{k: v for k, v in payload.items() if k in allowed})


# Strategy parameter grids used by walk-forward. Defaults are the values
# selected on the local 5.5-year A-share panel (2021-06 → 2026-12):
# short MA windows are dominated by whipsaw + fees, while 20/120 with a
# 200-day trend filter has the best risk-adjusted result; RSI(14) 30/70
# has the best median return and win rate.
STRATEGY_PARAM_GRIDS: Dict[str, List[Dict[str, Any]]] = {
    "buy_and_hold": [{}],
    "ma_cross": [
        {"fast": 20, "slow": 120},
        {"fast": 10, "slow": 60},
        {"fast": 20, "slow": 60},
    ],
    "ma_trend": [
        {"fast": 20, "slow": 120, "trend": 200},
        {"fast": 20, "slow": 60, "trend": 120},
        {"fast": 40, "slow": 120, "trend": 200},
    ],
    "rsi_reversion": [
        {"period": 14, "oversold": 30, "overbought": 70},
        {"period": 14, "oversold": 25, "overbought": 75},
        {"period": 14, "oversold": 35, "overbought": 65},
    ],
}


def strategy_warmup_bars(strategy: str, params: Optional[Dict[str, Any]] = None) -> int:
    """Bars needed before a strategy can emit its first valid signal."""
    settings = dict(params or {})
    if strategy == "ma_cross":
        return max(int(settings.get("slow") or 120), 2) + 2
    if strategy == "ma_trend":
        return max(
            int(settings.get("slow") or 120),
            int(settings.get("trend") or 200),
        ) + 2
    if strategy == "rsi_reversion":
        return int(settings.get("period") or 14) + 2
    return 2



@dataclass
class Fill:
    trade_date: date
    side: str
    quantity: int
    price: float
    fee: float
    tax: float
    transfer_fee: float
    amount: float
    cash_after: float
    position_after: int
    realized_pnl: Optional[float] = None
    trade_uid: str = ""

    def to_portfolio_trade_dict(self, *, symbol: str, market: str = "cn") -> Dict[str, Any]:
        """Shape-compatible with ``storage.PortfolioTrade`` for later replay."""
        return {
            "symbol": symbol,
            "market": market,
            "trade_date": self.trade_date.isoformat(),
            "side": self.side,
            "quantity": float(self.quantity),
            "price": self.price,
            "fee": round(self.fee + self.transfer_fee, 6),
            "tax": round(self.tax, 6),
            "trade_uid": self.trade_uid,
            "note": "portfolio_backtest_v1 simulated fill",
        }


@dataclass
class EquityPoint:
    date: date
    cash: float
    position: int
    close: float
    equity: float


@dataclass
class _Lot:
    quantity: int
    price: float
    buy_date: date


@dataclass
class _Rejection:
    trade_date: date
    side: str
    reason: str
    price: Optional[float] = None


def _dec(value: float) -> Decimal:
    return Decimal(str(value))


def _round_half_up(value: Decimal, tick: Decimal) -> Decimal:
    return (value / tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * tick


def _limit_prices(prev_close: float, limit_pct: float, tick: Decimal) -> Tuple[float, float]:
    base = _dec(prev_close)
    up = _round_half_up(base * (Decimal("1") + _dec(limit_pct)), tick)
    down = _round_half_up(base * (Decimal("1") - _dec(limit_pct)), tick)
    return float(up), float(down)


class PortfolioBacktestEngine:
    """Pure long-only daily-bar executor with A-share constraints."""

    def __init__(self, config: Optional[BacktestConfig] = None):
        self.config = config or BacktestConfig()

    # -- public API ------------------------------------------------------

    def run(
        self,
        *,
        bars: Sequence[PortfolioBar],
        signals: Optional[Dict[Any, str]] = None,
        code: str = "",
        market: str = "cn",
    ) -> Dict[str, Any]:
        cfg = self.config
        ordered = sorted(bars, key=lambda bar: bar.date)
        normalised_signals = self._normalise_signals(signals)

        assessment = pa.assess_window_adjustment(ordered)
        batch_assessment = pa.assess_window_batches(ordered)
        data_quality = {
            "bar_count": len(ordered),
            "adjustment": assessment,
            "batches": batch_assessment,
            "date_range": [
                ordered[0].date.isoformat() if ordered else None,
                ordered[-1].date.isoformat() if ordered else None,
            ],
        }
        unable = self._unable_reason(ordered, assessment)
        if unable:
            return {
                "engine": ENGINE_NAME,
                "code": code,
                "market": market,
                "able": False,
                "unable_reason": unable,
                "data_quality": data_quality,
                "config": asdict(cfg),
                "summary": None,
                "trades": [],
                "equity_curve": [],
                "rejected_orders": [],
                "limitations": list(LIMITATIONS),
            }

        cash = float(cfg.initial_cash)
        lots: List[_Lot] = []
        fills: List[Fill] = []
        rejections: List[_Rejection] = []
        equity: List[EquityPoint] = []
        pending: Optional[str] = None
        pending_reason: Optional[str] = None
        last_buy_date: Optional[date] = None
        realised: List[float] = []
        risk_exit_counts = {"stop_loss": 0, "take_profit": 0, "max_holding_days": 0}
        tick = _dec(cfg.tick_size)

        prev_close_by_date: Dict[date, float] = {}
        previous_close: Optional[float] = None
        for bar in ordered:
            prev_close_by_date[bar.date] = (
                float(bar.prev_close) if bar.prev_close else (previous_close or float(bar.open))
            )
            previous_close = float(bar.close)

        for index, bar in enumerate(ordered):
            today = bar.date
            prev_close = prev_close_by_date[today]
            limit_up, limit_down = _limit_prices(prev_close, cfg.limit_pct, tick)

            if pending in ("buy", "sell"):
                fill, rejection = self._try_fill(
                    bar=bar,
                    side=pending,  # type: ignore[arg-type]
                    cash=cash,
                    lots=lots,
                    last_buy_date=last_buy_date,
                    limit_up=limit_up,
                    limit_down=limit_down,
                    index=index,
                )
                if fill is not None:
                    cash = fill.cash_after
                    fills.append(fill)
                    if fill.side == "buy":
                        lots.append(_Lot(fill.quantity, fill.price, today))
                        last_buy_date = today
                    else:
                        if fill.realized_pnl is not None:
                            realised.append(fill.realized_pnl)
                        if pending_reason in risk_exit_counts:
                            risk_exit_counts[pending_reason] += 1
                        if not lots:
                            last_buy_date = None
                elif rejection is not None:
                    rejections.append(rejection)
                pending = None
                pending_reason = None

            position = sum(lot.quantity for lot in lots)
            equity.append(
                EquityPoint(
                    date=today,
                    cash=round(cash, 6),
                    position=position,
                    close=float(bar.close),
                    equity=round(cash + position * float(bar.close), 6),
                )
            )

            action = normalised_signals.get(today, "hold")
            risk_reason: Optional[str] = None
            if action == "hold" and lots:
                held = sum(lot.quantity for lot in lots)
                avg_cost = (
                    sum(lot.price * lot.quantity for lot in lots) / held
                    if held > 0
                    else 0.0
                )
                close = float(bar.close)
                if cfg.stop_loss_pct > 0 and close <= avg_cost * (1 - cfg.stop_loss_pct / 100):
                    risk_reason = "stop_loss"
                elif cfg.take_profit_pct > 0 and close >= avg_cost * (1 + cfg.take_profit_pct / 100):
                    risk_reason = "take_profit"
                elif (
                    cfg.max_holding_days > 0
                    and (today - lots[0].buy_date).days >= cfg.max_holding_days
                ):
                    risk_reason = "max_holding_days"
                if risk_reason is not None:
                    action = "sell"
            if action in ("buy", "sell"):
                pending = action
                pending_reason = risk_reason

        final_equity = equity[-1].equity if equity else float(cfg.initial_cash)
        summary = self._summary(
            equity=equity,
            fills=fills,
            realised=realised,
            final_equity=final_equity,
            rejections=rejections,
            risk_exit_counts=risk_exit_counts,
        )
        return {
            "engine": ENGINE_NAME,
            "code": code,
            "market": market,
            "able": True,
            "unable_reason": None,
            "data_quality": data_quality,
            "config": asdict(cfg),
            "summary": summary,
            "trades": [fill.to_portfolio_trade_dict(symbol=code or "UNKNOWN", market=market) for fill in fills],
            "equity_curve": [asdict(point) | {"date": point.date.isoformat()} for point in equity],
            "rejected_orders": [
                asdict(item) | {"trade_date": item.trade_date.isoformat()}
                for item in rejections
            ],
            "limitations": list(LIMITATIONS),
        }

    # -- internals -------------------------------------------------------

    @staticmethod
    def _normalise_signals(signals: Optional[Dict[Any, str]]) -> Dict[date, str]:
        result: Dict[date, str] = {}
        for key, action in (signals or {}).items():
            if isinstance(key, date):
                day = key
            else:
                try:
                    day = date.fromisoformat(str(key)[:10])
                except ValueError:
                    continue
            value = str(action or "").strip().lower()
            if value in ("buy", "sell", "hold"):
                result[day] = value
        return result

    @staticmethod
    def _unable_reason(bars: Sequence[PortfolioBar], assessment: Dict[str, Any]) -> Optional[str]:
        if len(bars) < 2:
            return "insufficient_bars"
        if assessment.get("applicable") and assessment.get("mixed"):
            return "mixed_price_adjustment"
        if assessment.get("applicable") and assessment.get("unknown_only"):
            return "unknown_price_adjustment"
        return None

    def _try_fill(
        self,
        *,
        bar: PortfolioBar,
        side: str,
        cash: float,
        lots: List[_Lot],
        last_buy_date: Optional[date],
        limit_up: float,
        limit_down: float,
        index: int,
    ) -> Tuple[Optional[Fill], Optional[_Rejection]]:
        cfg = self.config
        tick = _dec(cfg.tick_size)
        raw_open = _dec(bar.open)
        slip = _dec(cfg.slippage_ticks) * tick
        if side == "buy":
            price_dec = (raw_open + slip).quantize(tick, rounding=ROUND_CEILING)
        else:
            price_dec = (raw_open - slip).quantize(tick, rounding=ROUND_FLOOR)
        price = float(price_dec)
        if price <= 0:
            return None, _Rejection(bar.date, side, "非正成交价，拒绝成交", price)

        if side == "buy" and not cfg.allow_limit_up_buy and price >= limit_up - 1e-9:
            return None, _Rejection(bar.date, side, "涨停价不可买入（一字/开盘涨停）", price)
        if side == "sell" and not cfg.allow_limit_down_sell and price <= limit_down + 1e-9:
            return None, _Rejection(bar.date, side, "跌停价不可卖出", price)

        held = sum(lot.quantity for lot in lots)
        if side == "buy":
            if held > 0:
                return None, _Rejection(bar.date, side, "已有持仓，长仓策略不重复加仓", price)
            quantity = self._affordable_quantity(cash, price)
            if quantity < cfg.lot_size:
                return None, _Rejection(bar.date, side, "现金不足 1 手，拒绝缩量成交", price)
            amount = price * quantity
            commission = max(amount * cfg.commission_rate, cfg.min_commission)
            transfer_fee = amount * cfg.transfer_fee_rate
            total = amount + commission + transfer_fee
            if total > cash + 1e-9:
                quantity -= cfg.lot_size
                if quantity < cfg.lot_size:
                    return None, _Rejection(bar.date, side, "含费用后现金不足，拒绝成交", price)
                amount = price * quantity
                commission = max(amount * cfg.commission_rate, cfg.min_commission)
                transfer_fee = amount * cfg.transfer_fee_rate
                total = amount + commission + transfer_fee
            new_cash = cash - total
            return Fill(
                trade_date=bar.date,
                side="buy",
                quantity=quantity,
                price=price,
                fee=round(commission, 6),
                tax=0.0,
                transfer_fee=round(transfer_fee, 6),
                amount=round(amount, 6),
                cash_after=round(new_cash, 6),
                position_after=quantity,
                trade_uid=f"{ENGINE_NAME}-b{index}",
            ), None

        # sell
        if held <= 0:
            return None, _Rejection(bar.date, side, "无持仓可卖", price)
        if cfg.t_plus_1 and last_buy_date is not None and bar.date <= last_buy_date:
            return None, _Rejection(bar.date, side, "T+1 未满足，当日买入不可当日卖出", price)
        quantity = held
        amount = price * quantity
        commission = max(amount * cfg.commission_rate, cfg.min_commission)
        tax = amount * cfg.stamp_duty_rate
        transfer_fee = amount * cfg.transfer_fee_rate
        realised = 0.0
        remaining = quantity
        while remaining > 0 and lots:
            lot = lots[0]
            take = min(remaining, lot.quantity)
            realised += take * (price - lot.price)
            lot.quantity -= take
            if lot.quantity <= 0:
                lots.pop(0)
            remaining -= take
        new_cash = cash + amount - commission - tax - transfer_fee
        return Fill(
            trade_date=bar.date,
            side="sell",
            quantity=quantity,
            price=price,
            fee=round(commission, 6),
            tax=round(tax, 6),
            transfer_fee=round(transfer_fee, 6),
            amount=round(amount, 6),
            cash_after=round(new_cash, 6),
            position_after=0,
            realized_pnl=round(realised, 6),
            trade_uid=f"{ENGINE_NAME}-s{index}",
        ), None

    def _affordable_quantity(self, cash: float, price: float) -> int:
        cfg = self.config
        rough = cash / (price * (1 + cfg.commission_rate + cfg.transfer_fee_rate))
        lots = int(math.floor(rough / cfg.lot_size))
        return max(lots, 0) * cfg.lot_size

    def _summary(
        self,
        *,
        equity: List[EquityPoint],
        fills: List[Fill],
        realised: List[float],
        final_equity: float,
        rejections: List[_Rejection],
        risk_exit_counts: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        cfg = self.config
        initial = float(cfg.initial_cash)
        values = [point.equity for point in equity]
        returns = [
            values[i] / values[i - 1] - 1.0
            for i in range(1, len(values))
            if values[i - 1] > 0
        ]
        total_return_pct = (final_equity / initial - 1.0) * 100 if initial else 0.0
        periods = max(len(values) - 1, 1)
        cagr_pct = (
            ((final_equity / initial) ** (252.0 / periods) - 1.0) * 100
            if initial > 0 and final_equity > 0
            else None
        )
        sharpe = None
        sortino = None
        if len(returns) > 1:
            mean = sum(returns) / len(returns)
            variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
            std = math.sqrt(variance)
            sharpe = round(mean / std * math.sqrt(252), 6) if std > 0 else None
            downside = [min(0.0, r) for r in returns]
            downside_dev = math.sqrt(sum(d * d for d in downside) / len(returns))
            sortino = (
                round(mean / downside_dev * math.sqrt(252), 6)
                if downside_dev > 0
                else None
            )
        peak = values[0] if values else initial
        max_drawdown = 0.0
        for value in values:
            peak = max(peak, value)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - value) / peak)
        wins = sum(1 for item in realised if item > 0)
        gross_profit = sum(item for item in realised if item > 0)
        gross_loss = -sum(item for item in realised if item < 0)
        profit_factor = (
            round(gross_profit / gross_loss, 6)
            if gross_loss > 0
            else None
        )
        calmar = (
            round((cagr_pct / 100.0) / max_drawdown, 6)
            if cagr_pct is not None and max_drawdown > 0
            else None
        )
        return {
            "initial_cash": initial,
            "final_equity": round(final_equity, 6),
            "total_return_pct": round(total_return_pct, 6),
            "cagr_pct": round(cagr_pct, 6) if cagr_pct is not None else None,
            "sharpe_ratio": sharpe,
            "sortino_ratio": sortino,
            "calmar_ratio": calmar,
            "max_drawdown_pct": round(max_drawdown * 100, 6),
            "trade_count": len(fills),
            "closed_trade_count": len(realised),
            "closed_trade_win_rate_pct": (
                round(wins / len(realised) * 100, 6) if realised else None
            ),
            "realized_pnl": round(sum(realised), 6),
            "profit_factor": profit_factor,
            "avg_realized_pnl": (
                round(sum(realised) / len(realised), 6) if realised else None
            ),
            "rejected_order_count": len(rejections),
            "risk_exit_counts": dict(risk_exit_counts or {}),
            "equity_points": len(values),
        }


def limit_pct_for_code(code: str) -> float:
    """Coarse board-based daily limit (design reference: TSP price_limits.py).

    Main board 10%, ChiNext/STAR 20%, BSE 30%. Historical effective dates and
    ST-specific rules are intentionally not modelled (see LIMITATIONS).
    """
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if digits.startswith(("300", "301", "688", "689")):
        return 0.20
    if digits.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def signals_for_buy_and_hold(bars: Sequence[PortfolioBar]) -> Dict[date, str]:
    return {min(bar.date for bar in bars): "buy"} if bars else {}


def _sma(values: Sequence[float], index: int, window: int) -> float:
    return sum(values[index - window + 1 : index + 1]) / window


def _rsi(values: Sequence[float], index: int, period: int) -> float:
    gains = 0.0
    losses = 0.0
    for i in range(index - period + 1, index + 1):
        change = values[i] - values[i - 1]
        if change >= 0:
            gains += change
        else:
            losses -= change
    if losses == 0:
        return 100.0
    rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)


def signals_for_ma_cross(
    bars: Sequence[PortfolioBar], *, fast: int = 20, slow: int = 120
) -> Dict[date, str]:
    """Close-based MA cross; signals are attached to the *close* of day D.

    Defaults moved from 5/20 to 20/120 after the local panel sweep: short
    windows produced 130+ trades and negative returns after costs, while the
    long pair cut turnover by ~95% and kept a positive median.
    """
    ordered = sorted(bars, key=lambda bar: bar.date)
    closes = [
        float(bar.decision_close if bar.decision_close is not None else bar.close)
        for bar in ordered
    ]
    signals: Dict[date, str] = {}
    previous_diff: Optional[float] = None
    for i in range(len(ordered)):
        if i + 1 < slow:
            continue
        fast_ma = _sma(closes, i, fast)
        slow_ma = _sma(closes, i, slow)
        diff = fast_ma - slow_ma
        if previous_diff is not None:
            if previous_diff <= 0 < diff:
                signals[ordered[i].date] = "buy"
            elif previous_diff >= 0 > diff:
                signals[ordered[i].date] = "sell"
        previous_diff = diff
    return signals


def signals_for_ma_trend(
    bars: Sequence[PortfolioBar],
    *,
    fast: int = 20,
    slow: int = 120,
    trend: int = 200,
) -> Dict[date, str]:
    """MA cross entry gated by a long-term trend filter.

    Buys only when the fast/slow cross is above the trend MA; exits on the
    cross. This reduced average drawdown from ~49% to ~38% in the local
    panel and was the most robust trend variant.
    """
    ordered = sorted(bars, key=lambda bar: bar.date)
    closes = [
        float(bar.decision_close if bar.decision_close is not None else bar.close)
        for bar in ordered
    ]
    signals: Dict[date, str] = {}
    previous_diff: Optional[float] = None
    for i in range(len(ordered)):
        if i + 1 < max(slow, trend):
            continue
        fast_ma = _sma(closes, i, fast)
        slow_ma = _sma(closes, i, slow)
        diff = fast_ma - slow_ma
        above_trend = closes[i] >= _sma(closes, i, trend)
        if previous_diff is not None:
            if previous_diff <= 0 < diff and above_trend:
                signals[ordered[i].date] = "buy"
            elif previous_diff >= 0 > diff:
                signals[ordered[i].date] = "sell"
        previous_diff = diff
    return signals


def signals_for_rsi_reversion(
    bars: Sequence[PortfolioBar],
    *,
    period: int = 14,
    oversold: float = 30.0,
    overbought: float = 70.0,
) -> Dict[date, str]:
    """RSI mean reversion: buy oversold, sell overbought (close decisions)."""
    if period < 2:
        raise ValueError("RSI period must be >= 2")
    if not 0 < oversold < overbought < 100:
        raise ValueError("RSI thresholds must satisfy 0 < oversold < overbought < 100")
    ordered = sorted(bars, key=lambda bar: bar.date)
    closes = [
        float(bar.decision_close if bar.decision_close is not None else bar.close)
        for bar in ordered
    ]
    signals: Dict[date, str] = {}
    holding = False
    for i in range(period, len(ordered)):
        value = _rsi(closes, i, period)
        if not holding and value <= oversold:
            signals[ordered[i].date] = "buy"
            holding = True
        elif holding and value >= overbought:
            signals[ordered[i].date] = "sell"
            holding = False
    return signals
