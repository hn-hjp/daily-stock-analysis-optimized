# -*- coding: utf-8 -*-
"""
===================================
API · 模拟盘
===================================

移植自 tick-stock-panel ``/api/paper`` 路由族，挂到 ``/api/v1/paper``：

  * 账户      GET/POST/DELETE ``/account``，GET ``/accounts``
  * 总览      GET ``/overview``（盘中用实时价估算，estimating=true）
  * 委托      POST ``/orders``，GET ``/orders``，DELETE ``/orders/{id}``
  * 流水      GET ``/trades`` ``/positions`` ``/nav`` ``/stats`` ``/rounds``
  * 对比      GET ``/compare``
  * 设置      POST ``/settings`` ``/status`` ``/rebuild`` ``/settle``
  * 自动跟单  GET/POST ``/auto_rules``，PATCH/DELETE ``/auto_rules/{id}``
  * 竞技场    POST ``/arena/batch_create``
  * 引擎      GET ``/engine/status``，POST ``/engine/start|stop``，GET ``/events``
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Query

from api.v1.errors import api_error
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.paper import (
    AccountCreate,
    ArenaBatchCreate,
    AutoRuleCreate,
    AutoRuleUpdate,
    OrderCreate,
    SettleRequest,
    SettingsUpdate,
    StatusUpdate,
)
from src.paper import auto_rules, engine
from src.paper import domain as paper
from src.paper import paper_alerts

router = APIRouter(responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})
logger = logging.getLogger(__name__)


def _data_dir():
    return paper.default_data_dir()


def _resolve_account_id(account_id: Optional[str]) -> str:
    """Map an omitted/legacy ``default`` id to a real paper account."""
    return paper.resolve_account_id(_data_dir(), account_id)


def _acc(account_id: Optional[str]) -> dict:
    resolved = _resolve_account_id(account_id)
    acc = paper.get_account(_data_dir(), resolved)
    if acc is None:
        raise api_error(404, "paper_account_not_found", f"模拟账户不存在: {resolved}")
    return acc


def _held_prices(account_id: str) -> dict:
    """持仓标的当前价格：盘中优先实时报价。"""
    positions = paper.load_positions(_data_dir(), account_id)
    codes = [s for s, p in positions.items() if p["qty"] > 0]
    if not codes:
        return {}
    if engine.is_trading_session():
        live = engine.live_prices(codes)
        if live:
            return live
    return paper.latest_close_prices(_data_dir(), {c: p.get("asset_type", "stock") for c, p in positions.items() if c in codes})


# ── 账户 ────────────────────────────────────────────────
@router.get("/accounts", summary="账户列表（含最新净值）")
def list_accounts() -> dict:
    return {"accounts": paper.list_accounts(_data_dir())}


@router.get("/account", summary="账户详情")
def get_account(account_id: Optional[str] = Query(None)) -> dict:
    return _acc(account_id)


@router.post("/account", summary="创建账户（幂等）")
def create_account(body: AccountCreate) -> dict:
    try:
        acc = paper.create_account(
            _data_dir(),
            body.initial_cash,
            account_id=body.account_id or paper.DEFAULT_ACCOUNT_ID,
            name=body.name,
            **{
                k: v
                for k, v in {
                    "commission_pct": body.commission_pct,
                    "stamp_tax_pct": body.stamp_tax_pct,
                    "slippage_bps": body.slippage_bps,
                }.items()
                if v is not None
            },
            queue_limit_orders=body.queue_limit_orders,
        )
    except ValueError as exc:
        raise api_error(400, "paper_bad_request", str(exc)) from exc
    # 首个账户建立后自动拉起引擎（lifespan 启动时无账户属正常）
    try:
        if not engine.get_engine().status().get("running"):
            engine.start_engine()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[paper] engine auto-start failed: %s", exc)
    return acc


@router.delete("/account", summary="删除账户（有持仓/挂单需 force=true）")
def delete_account(
    account_id: Optional[str] = Query(None),
    force: bool = Query(False),
) -> dict:
    account_id = _resolve_account_id(account_id)
    summary, err = paper.delete_account(_data_dir(), account_id, force=force)
    if err:
        code = 404 if "不存在" in err else 409
        raise api_error(code, "paper_delete_refused", err)
    return {"deleted": account_id, **summary}


@router.post("/settings", summary="更新费用/排队设置")
def update_settings(body: SettingsUpdate) -> dict:
    account_id = _resolve_account_id(body.account_id)
    try:
        return paper.update_settings(
            _data_dir(),
            account_id,
            commission_pct=body.commission_pct,
            stamp_tax_pct=body.stamp_tax_pct,
            slippage_bps=body.slippage_bps,
            queue_limit_orders=body.queue_limit_orders,
        )
    except ValueError as exc:
        raise api_error(400, "paper_bad_request", str(exc)) from exc


@router.post("/status", summary="冻结 / 解冻账户")
def set_status(body: StatusUpdate) -> dict:
    account_id = _resolve_account_id(body.account_id)
    acc = _acc(account_id)
    acc["status"] = body.status
    paper.save_account(_data_dir(), acc, account_id)
    return acc


# ── 总览 / 持仓 ─────────────────────────────────────────
@router.get("/overview", summary="账户总览（持仓/盈亏/可用）")
def get_overview(
    account_id: Optional[str] = Query(None),
    estimating: Optional[bool] = Query(None, description="强制指定是否为盘中估算口径"),
) -> dict:
    account_id = _resolve_account_id(account_id)
    _acc(account_id)
    prices = _held_prices(account_id)
    use_live = bool(prices) and engine.is_trading_session()
    return paper.overview(
        _data_dir(),
        prices,
        account_id=account_id,
        estimating=estimating if estimating is not None else use_live,
    )


@router.get("/positions", summary="持仓明细")
def get_positions(account_id: Optional[str] = Query(None)) -> dict:
    ov = get_overview(account_id=account_id)
    return {"holdings": ov.get("holdings", []), "cash": ov.get("cash"), "market_value": ov.get("market_value")}


# ── 委托 ────────────────────────────────────────────────
@router.post("/orders", summary="下单")
def create_order(body: OrderCreate) -> dict:
    account_id = _resolve_account_id(body.account_id)
    _acc(account_id)
    order, err = paper.create_order(
        _data_dir(),
        body.symbol,
        body.side,
        account_id=account_id,
        qty=body.qty,
        amount=body.amount,
        order_type=body.order_type,
        asset_type=body.asset_type,
        ref_price=body.ref_price,
        source=body.source,
    )
    if order is None:
        raise api_error(400, "paper_order_rejected", err or "下单被拒绝")
    return order


@router.get("/orders", summary="委托列表（倒序）")
def list_orders(
    account_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None, description="pending/filled/expired/cancelled"),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    account_id = _resolve_account_id(account_id)
    orders = paper.load_orders(_data_dir(), account_id)
    if status:
        orders = [o for o in orders if o["status"] == status]
    orders.sort(key=lambda o: (o.get("created_at", ""), o.get("id", "")), reverse=True)
    return {"orders": orders[:limit], "total": len(orders)}


@router.delete("/orders/{order_id}", summary="撤单（仅 pending）")
def cancel_order(order_id: str, account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    order, err = paper.cancel_order(_data_dir(), order_id, account_id=account_id)
    if order is None:
        raise api_error(409, "paper_cancel_refused", err or "撤单失败")
    return order


# ── 流水 / 净值 / 统计 ─────────────────────────────────
@router.get("/trades", summary="成交台账（倒序）")
def list_trades(account_id: Optional[str] = Query(None), limit: int = Query(200, ge=1, le=2000)) -> dict:
    account_id = _resolve_account_id(account_id)
    fills = paper.load_fills(_data_dir(), account_id)
    fills.sort(key=lambda f: (f.get("date", ""), f.get("seq", 0)), reverse=True)
    return {"trades": fills[:limit], "total": len(fills)}


@router.get("/nav", summary="每日净值曲线")
def get_nav(account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    nav = paper.load_nav(_data_dir(), account_id)
    acc = paper.get_account(_data_dir(), account_id) or {}
    return {
        "nav": nav,
        "initial_cash": acc.get("initial_cash"),
        "benchmark": "000300.SH",
        "benchmark_close": next((n["benchmark_close"] for n in reversed(nav) if n.get("benchmark_close")), None),
    }


@router.get("/stats", summary="回合统计")
def get_stats(account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    return paper.stats(_data_dir(), account_id)


@router.get("/rounds", summary="FIFO 回合明细")
def get_rounds(account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    rounds = paper.round_trips(_data_dir(), account_id)
    return {"rounds": rounds, "total": len(rounds)}


@router.get("/compare", summary="多账户横向对比")
def compare(limit: int = Query(20, ge=1, le=100)) -> dict:
    accounts = paper.list_accounts(_data_dir())
    out = []
    for acc in accounts[:limit]:
        aid = acc["id"]
        prices = _held_prices(aid)
        use_live = bool(prices) and engine.is_trading_session()
        ov = paper.overview(_data_dir(), prices, account_id=aid, estimating=use_live)
        st = paper.stats(_data_dir(), aid)
        nav = paper.load_nav(_data_dir(), aid)
        out.append(
            {
                "account_id": aid,
                "name": acc.get("name"),
                "status": acc.get("status"),
                "initial_cash": ov.get("initial_cash"),
                "total": ov.get("total"),
                "cash": ov.get("cash"),
                "market_value": ov.get("market_value"),
                "total_pnl": ov.get("total_pnl"),
                "pnl_pct": round((ov.get("total", 0) / ov.get("initial_cash", 1) - 1) * 100, 2)
                if ov.get("initial_cash")
                else 0.0,
                "estimating": ov.get("estimating"),
                "holdings_count": len(ov.get("holdings", [])),
                "nav": nav,
                "last_nav_date": nav[-1]["date"] if nav else None,
                "created_at": acc.get("created_at"),
                **{k: st.get(k) for k in ("rounds", "win_rate", "profit_loss_ratio", "avg_holding_days", "realized_pnl", "max_drawdown")},
                "auto_rules": len(auto_rules.list_rules(_data_dir(), aid)),
            }
        )
    return {"accounts": out}


# ── 维护 ────────────────────────────────────────────────
@router.post("/rebuild", summary="由台账重建持仓与现金")
def rebuild(account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    positions = paper.rebuild_positions(_data_dir(), account_id)
    return {"positions": positions}


@router.post("/settle", summary="手动触发盘后结算（幂等）")
def settle(body: Optional[SettleRequest] = None) -> dict:
    body = body or SettleRequest()
    day = body.day or paper.cn_today().isoformat()
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise api_error(400, "paper_bad_request", f"day 非法: {day}") from exc
    if body.account_id:
        account_id = _resolve_account_id(body.account_id)
        _acc(account_id)
        return {
            "day": day,
            "results": {account_id: paper.settle_day(_data_dir(), day, account_id, force=body.force)},
        }
    results = {}
    for aid in paper.list_account_ids(_data_dir()):
        results[aid] = paper.settle_day(_data_dir(), day, aid, force=body.force)
    return {"day": day, "results": results}


# ── 自动跟单 ────────────────────────────────────────────
@router.get("/auto_rules", summary="自动跟单规则列表")
def list_rules(account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    return {"rules": auto_rules.list_rules(_data_dir(), account_id)}


@router.post("/auto_rules", summary="新建自动跟单规则")
def add_rule(body: AutoRuleCreate) -> dict:
    account_id = _resolve_account_id(body.account_id)
    _acc(account_id)
    rule, err = auto_rules.add_rule(
        _data_dir(),
        match_kind=body.match_kind,
        match_id=body.match_id,
        amount=body.amount,
        side=body.side,
        auto_sell_enabled=body.auto_sell_enabled,
        auto_sell_profit_pct=body.auto_sell_profit_pct,
        cooldown_days=body.cooldown_days,
        allow_reentry=body.allow_reentry,
        asset_type=body.asset_type,
        account_id=account_id,
    )
    if rule is None:
        raise api_error(400, "paper_rule_invalid", err or "规则无效")
    return rule


@router.patch("/auto_rules/{rule_id}", summary="修改/启停自动跟单规则")
def update_rule(rule_id: str, body: AutoRuleUpdate) -> dict:
    account_id = _resolve_account_id(body.account_id)
    rule, err = auto_rules.update_rule(
        _data_dir(),
        rule_id,
        enabled=body.enabled,
        amount=body.amount,
        cooldown_days=body.cooldown_days,
        auto_sell_enabled=body.auto_sell_enabled,
        auto_sell_profit_pct=body.auto_sell_profit_pct,
        allow_reentry=body.allow_reentry,
        account_id=account_id,
    )
    if rule is None:
        raise api_error(404, "paper_rule_not_found", err or "规则不存在")
    return rule


@router.delete("/auto_rules/{rule_id}", summary="删除自动跟单规则")
def remove_rule(rule_id: str, account_id: Optional[str] = Query(None)) -> dict:
    account_id = _resolve_account_id(account_id)
    res, err = auto_rules.remove_rule(_data_dir(), rule_id, account_id=account_id)
    if res is None:
        raise api_error(404, "paper_rule_not_found", err or "规则不存在")
    return res


# ── 竞技场 ──────────────────────────────────────────────
@router.post("/arena/batch_create", summary="批量建账户各绑同参数规则")
def arena_batch_create(body: ArenaBatchCreate) -> dict:
    import secrets

    created = []
    for _ in range(body.count):
        aid = f"arena_{secrets.token_hex(5)}"
        try:
            paper.create_account(_data_dir(), body.initial_cash, account_id=aid, name=f"{body.name_prefix}-{aid[-5:]}")
            rule, err = auto_rules.add_rule(
                _data_dir(),
                match_kind=body.match_kind,
                match_id=body.match_id,
                amount=body.amount,
                side=body.side,
                auto_sell_enabled=body.auto_sell_enabled,
                auto_sell_profit_pct=body.auto_sell_profit_pct,
                cooldown_days=body.cooldown_days,
                account_id=aid,
            )
            if rule is None:
                raise ValueError(err or "规则无效")
            created.append({"account_id": aid, "rule_id": rule["id"]})
        except ValueError as exc:
            paper.delete_account(_data_dir(), aid, force=True)
            for item in created:
                paper.delete_account(_data_dir(), item["account_id"], force=True)
            raise api_error(400, "paper_arena_failed", f"批量创建失败并已回滚: {exc}") from exc
    return {"created": created}


# ── 引擎 / 事件 ─────────────────────────────────────────
@router.get("/engine/status", summary="引擎状态")
def engine_status() -> dict:
    return engine.get_engine().status()


@router.post("/engine/start", summary="启动引擎")
def engine_start() -> dict:
    return engine.start_engine()


@router.post("/engine/stop", summary="停止引擎")
def engine_stop() -> dict:
    return engine.stop_engine()


@router.post("/engine/tick", summary="立即跑一轮撮合/自动跟单（便于验证）")
def engine_tick() -> dict:
    mgr = engine.get_engine()
    return {"fills": mgr.run_cycle(), "auto": mgr.run_auto(), "settle": mgr.settle_if_due()}


@router.get("/events", summary="成交事件流")
def get_events(limit: int = Query(50, ge=1, le=500)) -> dict:
    return {"events": paper_alerts.load_events(_data_dir(), limit)}
