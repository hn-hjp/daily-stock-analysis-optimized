# -*- coding: utf-8 -*-
"""模拟盘请求模型（移植自 tick-stock-panel api/paper.py 的 Pydantic 模型）。"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class AccountCreate(BaseModel):
    """创建模拟账户。"""

    initial_cash: float = Field(..., gt=0, description="初始资金（元）")
    account_id: Optional[str] = Field(None, description="账户 ID，缺省为 default")
    name: Optional[str] = Field(None, description="账户显示名")
    commission_pct: Optional[float] = Field(None, ge=0, le=0.01, description="佣金比例，默认万2.5")
    stamp_tax_pct: Optional[float] = Field(None, ge=0, le=0.05, description="印花税比例（仅卖出）")
    slippage_bps: Optional[float] = Field(None, ge=0, le=200, description="滑点（bps）")
    queue_limit_orders: bool = Field(False, description="是否在涨跌停/资金不足时排队顺延")


class OrderCreate(BaseModel):
    """下单。qty 与 amount 二选一。"""

    account_id: Optional[str] = Field(None, description="账户 ID；缺省自动选择已有账户")
    symbol: str = Field(..., description="标的代码（600519 / 000338 / 159272）")
    side: str = Field(..., pattern="^(buy|sell)$", description="buy / sell")
    qty: Optional[int] = Field(None, ge=1, description="股数（必须 100 股整数倍）")
    amount: Optional[float] = Field(None, gt=0, description="金额（按参考价折算百股）")
    order_type: str = Field("market", pattern="^(market|next_open|close)$", description="market 即时 / next_open 次日开盘 / close 当日收盘")
    ref_price: Optional[float] = Field(None, gt=0, description="参考价（amount 模式必填，买卖资金/可卖校验用）")
    asset_type: Optional[str] = Field(None, pattern="^(stock|etf)$", description="资产类型，缺省按代码推断")
    source: str = Field("manual", description="委托来源标记")


class SettingsUpdate(BaseModel):
    """账户设置（费用与排队开关）。"""

    account_id: Optional[str] = Field(None, description="账户 ID；缺省自动选择已有账户")
    commission_pct: Optional[float] = Field(None, ge=0, le=0.01)
    stamp_tax_pct: Optional[float] = Field(None, ge=0, le=0.05)
    slippage_bps: Optional[float] = Field(None, ge=0, le=200)
    queue_limit_orders: Optional[bool] = None


class StatusUpdate(BaseModel):
    """冻结 / 解冻账户。"""

    account_id: Optional[str] = Field(None, description="账户 ID；缺省自动选择已有账户")
    status: str = Field(..., pattern="^(active|frozen)$")


class AutoRuleCreate(BaseModel):
    """新建自动跟单规则。"""

    account_id: Optional[str] = Field(None, description="账户 ID；缺省自动选择已有账户")
    match_kind: str = Field(..., pattern="^(rule|strategy)$", description="rule=告警规则 / strategy=选股策略")
    match_id: Any = Field(..., description="告警规则 ID 或选股策略标识")
    side: str = Field("buy", pattern="^(buy|sell)$")
    amount: Optional[float] = Field(None, gt=0, description="单次买入金额，缺省为可用资金 10%")
    auto_sell_enabled: bool = Field(False, description="买入成交后浮盈达到阈值挂次日开盘卖出")
    auto_sell_profit_pct: float = Field(0.0, ge=0, le=1, description="止盈阈值（0.05 = 5%）")
    cooldown_days: int = Field(1, ge=0, le=365, description="同标的冷却交易日（自然日近似）")
    allow_reentry: bool = Field(False, description="已持仓时是否允许再次买入")
    asset_type: Optional[str] = Field(None, pattern="^(stock|etf)$")


class AutoRuleUpdate(BaseModel):
    """修改自动跟单规则。"""

    account_id: Optional[str] = Field(None, description="账户 ID；缺省自动选择已有账户")
    enabled: Optional[bool] = None
    amount: Optional[float] = Field(None, gt=0)
    cooldown_days: Optional[int] = Field(None, ge=0, le=365)
    auto_sell_enabled: Optional[bool] = None
    auto_sell_profit_pct: Optional[float] = Field(None, ge=0, le=1)
    allow_reentry: Optional[bool] = None


class ArenaBatchCreate(BaseModel):
    """批量建账户（竞技场）：同本金同费率，各绑一条同参数规则。"""

    count: int = Field(..., ge=2, le=20, description="账户数量")
    initial_cash: float = Field(..., gt=0)
    match_kind: str = Field("rule", pattern="^(rule|strategy)$")
    match_id: Any = Field(...)
    side: str = Field("buy", pattern="^(buy|sell)$")
    amount: Optional[float] = Field(None, gt=0)
    cooldown_days: int = Field(1, ge=0, le=365)
    auto_sell_enabled: bool = Field(False)
    auto_sell_profit_pct: float = Field(0.0, ge=0, le=1)
    name_prefix: str = Field("arena", max_length=16)


class SettleRequest(BaseModel):
    """手动触发盘后结算（默认今天）。"""

    account_id: Optional[str] = Field(None, description="只结算指定账户")
    day: Optional[str] = Field(None, description="结算日期 YYYY-MM-DD，默认今天")
    force: bool = Field(False, description="true 时忽略当日已结算标记强制重跑（会重复顺延/除权计数）")
