# -*- coding: utf-8 -*-
"""模拟盘自动跟单规则（移植自 tick-stock-panel app/strategy/paper_auto.py）。

DSA 映射：
- ``rule``     → DSA 告警规则（alert_rules.id），由 alert_triggers 新触发驱动；
- ``strategy`` → DSA 选股策略（screening_runs.strategy），由新入选标的驱动，
  语义固定为「次日开盘买入」，不做卖出（选股批处理没有离场信号）；
- ``auto``     → 不移植（原版按策略方向推断买卖，DSA 无等价方向来源）。

与账户的绑定方式保持原版：账户放在自动规则目录里，一个账户一张规则表；
盘后结算时：次日开盘买入 → 买入后自动挂「当日收盘卖出」（T+1 校验可卖）。
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.paper import domain as paper

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))
VALID_KINDS = ("rule", "strategy")
VALID_SIDES = ("buy", "sell")
DEFAULT_COOLDOWN_DAYS = 1
MAX_SKIPPED_EVENTS = 100


def _rules_path(data_dir: Path, account_id: str = paper.DEFAULT_ACCOUNT_ID) -> Path:
    d = paper._root(data_dir, account_id) / "auto_rules"
    d.mkdir(parents=True, exist_ok=True)
    return d / "rules.json"


def _load(data_dir: Path, account_id: str) -> dict:
    p = _rules_path(data_dir, account_id)
    if not p.exists():
        return {"updated_at": None, "rules": [], "last_pull_keys": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"updated_at": None, "rules": [], "last_pull_keys": {}}


def _save(data_dir: Path, state: dict, account_id: str) -> None:
    state["updated_at"] = paper._now_iso()
    paper.atomic_write_text(_rules_path(data_dir, account_id), json.dumps(state, ensure_ascii=False, indent=2))


def _cooldown_key(rule: dict, event: dict) -> str:
    day = event.get("date") or event.get("day") or ""
    return f"{rule['id']}|{event['kind']}|{event.get('match_id')}|{event['symbol']}|{event['side']}|{day}"


def _update_skipped(state: dict, key: str, reason: str, symbol: str, rule_id: str) -> None:
    queue = state.setdefault("skipped_events", [])
    queue.append({"at": paper._now_iso(), "key": key, "symbol": symbol, "rule_id": rule_id, "reason": reason})
    if len(queue) > MAX_SKIPPED_EVENTS:
        del queue[:-MAX_SKIPPED_EVENTS]


def _rule_order_amount(rule: dict) -> float:
    if "amount" in rule and rule["amount"] is not None:
        return float(rule["amount"])
    try:
        ref = rule.get("amount_snapshot") or {}
        if ref and "cash" in ref:
            return float(ref["cash"]) * float(rule.get("ratio", 0.1))
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def _order_buy_and_auto_sell(data_dir: Path, event: dict, rule: dict, acc: dict, account_id: str) -> Tuple[bool, str]:
    amount = _rule_order_amount(rule)
    price = _event_price(event) or paper.latest_close_prices(data_dir, [(event["symbol"], rule.get("asset_type") or paper.guess_asset_type(event["symbol"]))]).get(event["symbol"])
    if price is None or price <= 0:
        return False, "无参考价"
    qty = paper.qty_from_amount(amount, price)
    if qty <= 0:
        return False, "金额不足一手"
    order, err = paper.create_order(
        data_dir,
        event["symbol"],
        "buy",
        account_id=account_id,
        qty=qty,
        order_type="next_open",
        asset_type=rule.get("asset_type") or None,
        ref_price=price,
        source=f"auto:{rule['kind']}:{rule['match_id']}",
    )
    if order is None:
        return False, err or "下单失败"
    order["rule_id"] = rule["id"]
    order["amount"] = amount
    order["target_amount"] = amount
    paper.save_order(data_dir, order, account_id)
    return True, "已挂次日开盘买入"


def _event_price(event: dict) -> Optional[float]:
    try:
        v = event.get("price") or event.get("trigger_price")
        return float(v) if v else None
    except (TypeError, ValueError):
        return None


def process_events(
    data_dir: Path, events: List[dict], account_id: str = paper.DEFAULT_ACCOUNT_ID
) -> List[dict]:
    """规则驱动：把事件匹配到规则并下单。幂等键 + 冷却日 + 持仓/待卖守卫。"""
    results: List[dict] = []
    if not events:
        return results
    with paper.PAPER_LOCK:
        state = _load(data_dir, account_id)
        acc = paper.get_account(data_dir, account_id)
        if acc is None or acc.get("status") != "active":
            return results
        enabled = [r for r in state.get("rules", []) if r.get("enabled")]
        if not enabled:
            return results
        today = paper.cn_today()
        pulls = state.setdefault("last_pull_keys", {})
        for event in events:
            for rule in enabled:
                if _cooldown_key(rule, event) in pulls:
                    continue
                if rule["kind"] != event["kind"] or str(rule["match_id"]) != str(event.get("match_id")):
                    continue
                if rule.get("side") != event["side"]:
                    continue
                if rule.get("last_triggered_at"):
                    try:
                        last = datetime.fromisoformat(rule["last_triggered_at"]).astimezone(_CN_TZ).date()
                        cooldown = int(rule.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
                        if (today - last).days < cooldown:
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                symbol = event["symbol"]
                if event["side"] == "sell":
                    pos = paper.load_positions(data_dir, account_id).get(symbol)
                    if pos is None or pos["qty"] <= 0:
                        continue
                elif not rule.get("allow_reentry", True):
                    pos = paper.load_positions(data_dir, account_id).get(symbol)
                    if pos is not None and pos["qty"] > 0:
                        continue
                key = _cooldown_key(rule, event)
                if rule.get("side") == "buy":
                    ok, msg = _order_buy_and_auto_sell(data_dir, event, rule, acc, account_id)
                else:
                    pos = paper.load_positions(data_dir, account_id).get(symbol)
                    qty = int(pos["available_qty"]) if pos else 0
                    if qty <= 0:
                        _update_skipped(state, key, "无可卖数量（T+1）", symbol, rule["id"])
                        continue
                    order, err = paper.create_order(
                        data_dir,
                        symbol,
                        "sell",
                        account_id=account_id,
                        qty=paper.normalize_qty(qty),
                        order_type="next_open",
                        source=f"auto:{rule['kind']}:{rule['match_id']}",
                    )
                    ok = order is not None
                    msg = err or "已挂次日开盘卖出"
                    if order is not None:
                        order["rule_id"] = rule["id"]
                        paper.save_order(data_dir, order, account_id)
                if not ok:
                    _update_skipped(state, key, msg, symbol, rule["id"])
                    continue
                pulls[key] = {"at": paper._now_iso(), "symbol": symbol, "rule_id": rule["id"]}
                rule["last_triggered_at"] = paper._now_iso()
                results.append({"rule_id": rule["id"], "symbol": symbol, "side": event["side"], "message": msg})
        _save(data_dir, state, account_id)
        return results


def auto_sell_sweep(
    data_dir: Path, prices: Dict[str, float], account_id: str = paper.DEFAULT_ACCOUNT_ID
) -> List[dict]:
    """auto_sell 规则巡检：跟单买入已成交且浮盈达到阈值 → 挂次日开盘卖出（有可卖数量才挂）。

    对应原版 auto_sell_enabled + auto_sell_profit_pct 的「止盈离场」语义；不处理止损。
    """
    out: List[dict] = []
    state = _load(data_dir, account_id)
    rules = [r for r in state.get("rules", []) if r.get("enabled") and r.get("auto_sell_enabled")]
    if not rules:
        return out
    with paper.PAPER_LOCK:
        orders = paper.load_orders(data_dir, account_id)
        pending_sell_symbols = {o["symbol"] for o in orders if o["status"] == "pending" and o["side"] == "sell"}
        for rule in rules:
            profit_pct = float(rule.get("auto_sell_profit_pct") or 0)
            for order in orders:
                if order.get("rule_id") != rule["id"] or order["side"] != "buy" or order["status"] != "filled":
                    continue
                symbol = order["symbol"]
                if symbol in pending_sell_symbols:
                    continue
                price = prices.get(symbol) or order.get("fill_price")
                if not price or not order.get("fill_price"):
                    continue
                gain = float(price) / float(order["fill_price"]) - 1
                if gain < profit_pct:
                    continue
                pos = paper.load_positions(data_dir, account_id).get(symbol)
                qty = int(pos["available_qty"]) if pos else 0
                if qty <= 0:
                    continue
                sell_order, err = paper.create_order(
                    data_dir,
                    symbol,
                    "sell",
                    account_id=account_id,
                    qty=paper.normalize_qty(qty),
                    order_type="next_open",
                    source=f"auto_sell:{rule['id']}",
                )
                if sell_order is None:
                    out.append({"rule_id": rule["id"], "symbol": symbol, "message": err or "卖出下单失败"})
                    continue
                sell_order["rule_id"] = rule["id"]
                paper.save_order(data_dir, sell_order, account_id)
                pending_sell_symbols.add(symbol)
                out.append(
                    {
                        "rule_id": rule["id"],
                        "symbol": symbol,
                        "message": f"浮盈 {gain * 100:.2f}% ≥ {profit_pct * 100:.2f}%，已挂次日开盘卖出",
                    }
                )
    return out


def add_rule(
    data_dir: Path,
    *,
    match_kind: str,
    match_id,
    amount: Optional[float] = None,
    side: str = "buy",
    auto_sell_enabled: bool = False,
    auto_sell_profit_pct: float = 0.0,
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS,
    allow_reentry: bool = False,
    asset_type: Optional[str] = None,
    account_id: str = paper.DEFAULT_ACCOUNT_ID,
) -> Tuple[Optional[dict], Optional[str]]:
    try:
        match_id = int(match_id)
    except (TypeError, ValueError):
        return None, f"match_id 必须是整数: {match_id!r}"
    if match_kind not in VALID_KINDS:
        return None, f"match_kind 必须是 {VALID_KINDS} 之一"
    if match_kind == "strategy" and side != "buy":
        return None, "strategy 只能做买入（选股批处理没有离场信号）"
    if side not in VALID_SIDES:
        return None, f"side 非法: {side!r}"
    amount = None if amount is None else float(amount)
    if amount is not None and amount <= 0:
        return None, "amount 必须是正数"
    if auto_sell_enabled and side != "buy":
        return None, "auto_sell 只适用于买入规则"
    if asset_type is not None and asset_type not in ("stock", "etf"):
        return None, "asset_type 只能是 stock 或 etf"
    acc = paper.get_account(data_dir, account_id)
    if acc is None:
        return None, "尚未创建模拟账户"
    eff_amount = amount if amount is not None else max(float(acc["cash"]) * 0.1, 1000.0)
    with paper.PAPER_LOCK:
        state = _load(data_dir, account_id)
        rule = {
            "id": f"rule_{uuid.uuid4().hex[:8]}",
            "account_id": account_id,
            "kind": match_kind,
            "match_id": match_id,
            "side": side,
            "amount": amount,
            "amount_snapshot": {"cash": float(acc["cash"]), "captured_at": paper._now_iso()},
            "asset_type": asset_type,
            "auto_sell_enabled": bool(auto_sell_enabled),
            "auto_sell_profit_pct": float(auto_sell_profit_pct) if auto_sell_enabled else 0.0,
            "cooldown_days": int(cooldown_days),
            "allow_reentry": bool(allow_reentry),
            "enabled": True,
            "last_triggered_at": None,
            "created_at": paper._now_iso(),
        }
        state.setdefault("rules", []).append(rule)
        _save(data_dir, state, account_id)
        logger.info(
            "paper auto rule %s %s:%s amount=%s asset=%s", rule["id"], match_kind, match_id, eff_amount, asset_type
        )
        return rule, None


def list_rules(data_dir: Path, account_id: str = paper.DEFAULT_ACCOUNT_ID) -> List[dict]:
    state = _load(data_dir, account_id)
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in state.get("rules", [])]


def update_rule(
    data_dir: Path,
    rule_id: str,
    *,
    enabled: Optional[bool] = None,
    amount: Optional[float] = None,
    cooldown_days: Optional[int] = None,
    auto_sell_enabled: Optional[bool] = None,
    auto_sell_profit_pct: Optional[float] = None,
    allow_reentry: Optional[bool] = None,
    account_id: str = paper.DEFAULT_ACCOUNT_ID,
) -> Tuple[Optional[dict], Optional[str]]:
    with paper.PAPER_LOCK:
        state = _load(data_dir, account_id)
        for rule in state.get("rules", []):
            if rule["id"] != rule_id:
                continue
            if amount is not None:
                amount = float(amount)
                if amount <= 0:
                    return None, "amount 必须是正数"
                rule["amount"] = amount
            if cooldown_days is not None:
                rule["cooldown_days"] = max(0, int(cooldown_days))
            if auto_sell_enabled is not None:
                if rule["side"] != "buy":
                    return None, "auto_sell 只适用于买入规则"
                rule["auto_sell_enabled"] = bool(auto_sell_enabled)
            if auto_sell_profit_pct is not None:
                rule["auto_sell_profit_pct"] = float(auto_sell_profit_pct)
            if allow_reentry is not None:
                rule["allow_reentry"] = bool(allow_reentry)
            if enabled is not None:
                rule["enabled"] = bool(enabled)
            _save(data_dir, state, account_id)
            return {k: v for k, v in rule.items() if not k.startswith("_")}, None
        return None, "规则不存在"


def remove_rule(
    data_dir: Path, rule_id: str, account_id: str = paper.DEFAULT_ACCOUNT_ID
) -> Tuple[Optional[dict], Optional[str]]:
    with paper.PAPER_LOCK:
        state = _load(data_dir, account_id)
        rules = state.get("rules", [])
        kept = [r for r in rules if r["id"] != rule_id]
        if len(kept) == len(rules):
            return None, "规则不存在"
        state["rules"] = kept
        _save(data_dir, state, account_id)
        return {"removed": rule_id}, None
