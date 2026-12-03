"""Read-only aggregation of actually-held symbols across portfolio accounts.

The watchlist (``STOCK_LIST``) is a *collection of interest*: symbols a user
wants to observe.  Holdings are a *fact*: symbols the user currently owns, which
are replayed from the portfolio trades/imports.  Historically the daily analysis
pool only looked at ``STOCK_LIST``, so users had to copy held symbols into the
watchlist just to keep them analyzed.  This module exposes the holdings universe
as a first-class, read-only view so the two concepts can stay separate.

All helpers are fail-open by design: a portfolio read failure must never break
analysis or the home page.  Callers get an empty list and a warning log instead.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, Iterable, List, Optional

from src.services.watchlist_service import (
    canonicalize_watchlist_code,
    watchlist_match_key,
)

logger = logging.getLogger(__name__)

# Replayed quantities are floats; treat anything at or below this as closed.
_QTY_EPSILON = 1e-9


def _portfolio_service():
    # Imported lazily so that importing this module does not pull in portfolio
    # dependencies (and their config bootstrapping) for pure watchlist callers.
    from src.services.portfolio_service import PortfolioService

    return PortfolioService()


def collect_holdings(as_of: Optional[date] = None) -> Dict[str, Any]:
    """Return distinct held symbols (quantity > 0) across all active accounts.

    Args:
        as_of: Snapshot date; defaults to today.

    Returns:
        ``{"as_of": iso-date, "account_count": int, "items": [...]}`` where each
        item aggregates the same symbol held in one or more accounts.
    """
    as_of_date = as_of or date.today()
    service = _portfolio_service()
    snapshot = service.get_portfolio_snapshot(
        account_id=None,
        as_of=as_of_date,
        cost_method="fifo",
        include_realtime=False,
        read_only=True,
    )

    aggregated: Dict[str, Dict[str, Any]] = {}
    account_ids: set[int] = set()

    for account in snapshot.get("accounts", []) or []:
        account_id = account.get("account_id")
        account_name = account.get("account_name")
        if account_id is not None:
            account_ids.add(int(account_id))
        for position in account.get("positions", []) or []:
            raw_symbol = str(position.get("symbol") or "").strip()
            if not raw_symbol:
                continue
            try:
                quantity = float(position.get("quantity") or 0.0)
            except (TypeError, ValueError):
                quantity = 0.0
            if quantity <= _QTY_EPSILON:
                continue

            symbol = canonicalize_watchlist_code(raw_symbol)
            key = watchlist_match_key(symbol)
            entry = aggregated.get(key)
            if entry is None:
                entry = {
                    "symbol": symbol,
                    "name": position.get("name"),
                    "market": position.get("market"),
                    "currency": position.get("currency"),
                    "quantity": 0.0,
                    "avg_cost": 0.0,
                    "total_cost": 0.0,
                    "market_value_base": 0.0,
                    "unrealized_pnl_base": 0.0,
                    "last_price": 0.0,
                    "price_source": position.get("price_source") or "unknown",
                    "price_date": position.get("price_date"),
                    "price_stale": bool(position.get("price_stale")),
                    "accounts": [],
                    "match_key": key,
                }
                aggregated[key] = entry

            entry["quantity"] += quantity
            entry["total_cost"] += float(position.get("total_cost") or 0.0)
            entry["market_value_base"] += float(position.get("market_value_base") or 0.0)
            entry["unrealized_pnl_base"] += float(position.get("unrealized_pnl_base") or 0.0)
            if entry["quantity"] > _QTY_EPSILON:
                entry["avg_cost"] = entry["total_cost"] / entry["quantity"]
            # Latest available price wins; stale flags accumulate conservatively.
            last_price = float(position.get("last_price") or 0.0)
            if last_price > 0:
                entry["last_price"] = last_price
            entry["price_stale"] = entry["price_stale"] or bool(position.get("price_stale"))
            if not entry.get("name") and position.get("name"):
                entry["name"] = position.get("name")
            entry["accounts"].append(
                {
                    "account_id": account_id,
                    "account_name": account_name,
                    "quantity": quantity,
                }
            )

    items: List[Dict[str, Any]] = []
    for entry in aggregated.values():
        entry.pop("match_key", None)
        entry["quantity"] = round(entry["quantity"], 6)
        entry["avg_cost"] = round(entry["avg_cost"], 6)
        entry["total_cost"] = round(entry["total_cost"], 6)
        entry["market_value_base"] = round(entry["market_value_base"], 6)
        entry["unrealized_pnl_base"] = round(entry["unrealized_pnl_base"], 6)
        entry["last_price"] = round(entry["last_price"], 6)
        entry["account_count"] = len(entry["accounts"])
        items.append(entry)

    items.sort(key=lambda item: (-float(item.get("market_value_base") or 0.0), item["symbol"]))

    return {
        "as_of": as_of_date.isoformat(),
        "account_count": len(account_ids),
        "item_count": len(items),
        "items": items,
    }


def held_watchlist_codes(as_of: Optional[date] = None) -> List[str]:
    """Fail-open list of held symbols in canonical watchlist form."""
    try:
        payload = collect_holdings(as_of=as_of)
    except Exception as exc:  # noqa: BLE001 - fail-open on purpose
        logger.warning("Unable to collect portfolio holdings: %s", exc)
        return []
    return [str(item["symbol"]) for item in payload.get("items", []) if item.get("symbol")]


def merge_with_holdings(
    codes: Iterable[str],
    *,
    as_of: Optional[date] = None,
) -> List[str]:
    """Union watchlist ``codes`` with held symbols, deduped by watchlist identity.

    Original watchlist entries keep their order and spelling; held symbols that
    are not already present are appended.  Returns the original list unchanged
    when holdings cannot be read.
    """
    base = [str(code) for code in codes if str(code or "").strip()]
    held = held_watchlist_codes(as_of=as_of)
    if not held:
        return base

    seen = set()
    merged: List[str] = []
    for code in base:
        try:
            key = watchlist_match_key(code)
        except Exception:  # noqa: BLE001 - never fail analysis on parsing
            key = f"raw:{code}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(code)
    for code in held:
        try:
            key = watchlist_match_key(code)
        except Exception:  # noqa: BLE001
            key = f"raw:{code}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(code)
    return merged
