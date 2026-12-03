# -*- coding: utf-8 -*-
"""DSA 模拟盘（移植自 tick-stock-panel paper trading）。

对外入口：
- ``domain``      账务域（账户 / 订单 / 台账 / 重放 / 撮合 / 结算 / 净值 / 统计）
- ``auto_rules``  自动跟单规则（告警规则 / 选股策略 → 次日开盘委托）
- ``engine``      运行时引擎（盘中撮合 / 自动跟单 / 盘后结算）
- ``paper_alerts``成交事件出口（events.jsonl）
"""
from src.paper.domain import (  # noqa: F401
    DEFAULT_ACCOUNT_ID,
    PAPER_LOCK,
    cancel_order,
    create_account,
    create_order,
    default_data_dir,
    delete_account,
    evaluate_intraday,
    get_account,
    list_account_ids,
    list_accounts,
    load_fills,
    load_nav,
    load_orders,
    load_positions,
    overview,
    rebuild_positions,
    round_trips,
    settle_day,
    stats,
    update_settings,
)
