# -*- coding: utf-8 -*-
"""日线 OHLC 复权口径的集中定义与解析。

问题背景
--------
不同行情数据源返回的日线价格口径并不一致：有的返回前复权价（qfq），
有的返回不复权价。而 ``stock_daily`` 表按 ``(code, date)`` 唯一，
``save_daily_data`` 的 upsert 会让后来的数据源静默覆盖前一个数据源的
OHLC，导致同一条 K 线序列混入不同口径的价格，进而扭曲 MA、pct_chg、
选股动量因子与回测收益。

设计原则
--------
1. **只登记有源码依据的映射**，没有明确依据的源一律 ``unknown``，
   绝不把猜测当成事实写进历史数据。
2. ``TickPlusFetcher`` / ``TickFlowFetcher`` 的口径由 ``kline_adjust``
   配置动态决定，不能由源名静态推断，必须由 ``df.attrs`` 提供。
3. 写入策略由环境变量控制，默认 ``guard``；``allow`` 可一键恢复旧行为。
"""
from __future__ import annotations

import os
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

FORWARD = "forward"      # 前复权 (qfq)
BACKWARD = "backward"    # 后复权 (hfq)
NONE = "none"            # 不复权
UNKNOWN = "unknown"      # 无法判定（未知源 / 缺标记的历史行）

VALID_ADJUSTMENTS: FrozenSet[str] = frozenset({FORWARD, BACKWARD, NONE, UNKNOWN})

# 数据源 -> 复权口径。每条都在源码中有明确依据；新增数据源时请同步登记。
# 生产库实测（2026-11-28）：TushareFetcher 2,720 行、TencentFetcher 1,245 行、
# AkshareFetcher 1,120 行、EfinanceFetcher 39 行，其中 4 只股票跨两个口径分段。
SOURCE_ADJUSTMENT: Dict[str, str] = {
    "AkshareFetcher": FORWARD,      # akshare_fetcher.py:766,918  adjust="qfq"
    "EfinanceFetcher": FORWARD,     # efinance_fetcher.py:463,563  fqt=1
    "BaostockFetcher": FORWARD,     # baostock_fetcher.py:232      adjustflag="2"
    "TencentFetcher": FORWARD,      # tencent_fetcher.py:27,58     qfq K-line
    "YfinanceFetcher": FORWARD,     # yfinance_fetcher.py:258      auto_adjust=True
    "TushareFetcher": NONE,         # tushare_fetcher.py:788-878   daily(), 未取 adj_factor
    "LongbridgeFetcher": NONE,      # longbridge_fetcher.py:717    AdjustType.NoAdjust
    # 动态口径源：由 df.attrs["price_adjustment"] 提供，源名本身不足以判定。
    "TickPlusFetcher": UNKNOWN,     # tickplus_fetcher.py:24,123
    "TickFlowFetcher": UNKNOWN,     # tickflow_fetcher.py:103-104
    # AlphaVantage / Finnhub / Futu / Pytdx / Miaoxiang / 其他：无明确声明，
    # 不猜测，落到 UNKNOWN。
}

ATTR_KEY = "price_adjustment"
# B2: a fetcher may declare its adjustment contract on the DataFrame. The
# declaration is checked *before* the static SOURCE_ADJUSTMENT map, so adding
# a new source no longer requires editing this module. A dynamic per-request
# value in ``df.attrs[ATTR_KEY]`` still wins (TickFlow/TickPlus kline_adjust).
DECLARED_ATTR_KEY = "price_adjustment_declared"
DECLARED_BASIS_ATTR_KEY = "price_adjustment_basis"
BATCH_ATTR_KEY = "source_batch_id"

POLICY_ENV = "STOCK_DAILY_ADJUSTMENT_POLICY"
POLICY_GUARD = "guard"   # 默认：拒绝跨口径覆盖
POLICY_ALLOW = "allow"   # 应急：恢复改动前的静默覆盖行为
VALID_POLICIES: FrozenSet[str] = frozenset({POLICY_GUARD, POLICY_ALLOW})

_ALIASES: Dict[str, str] = {
    "forward": FORWARD, "qfq": FORWARD, "前复权": FORWARD,
    "backward": BACKWARD, "hfq": BACKWARD, "后复权": BACKWARD,
    "none": NONE, "raw": NONE, "no_adjust": NONE, "noadjust": NONE,
    "noadjustment": NONE, "不复权": NONE,
    "unknown": UNKNOWN, "": UNKNOWN, "null": UNKNOWN, "none_type": UNKNOWN,
}


def normalize_adjustment(value: Any) -> str:
    """把任意写法归一到受控值域；无法识别的输入一律 ``UNKNOWN``。"""
    if value is None:
        return UNKNOWN
    try:
        key = str(value).strip().lower()
    except Exception:  # noqa: BLE001 - defensive: never let a bad marker break a write
        return UNKNOWN
    return _ALIASES.get(key, UNKNOWN)


def resolve_price_adjustment(
    data_source: Any = None,
    df: Any = None,
    explicit: Optional[str] = None,
    declared: Optional[str] = None,
) -> str:
    """解析本批次日线的复权口径。

    优先级：``explicit`` > ``df.attrs["price_adjustment"]``（动态口径） >
    ``declared`` / ``df.attrs["price_adjustment_declared"]``（数据源声明） >
    源名静态映射 > UNKNOWN。

    ``declared`` 只在归一化后是明确口径时才覆盖静态映射：一个未声明或
    写错声明的 fetcher 必须回落既有行为，不能把整条序列标成 unknown。
    ``df.attrs`` 由 ``BaseFetcher`` 的清洗/指标计算链路透传（均为 ``df.copy()``）。
    """
    if explicit is not None:
        return normalize_adjustment(explicit)
    attrs = getattr(df, "attrs", None) if df is not None else None
    if not isinstance(attrs, dict):
        attrs = {}
    if ATTR_KEY in attrs:
        return normalize_adjustment(attrs[ATTR_KEY])

    raw_declared = declared if declared is not None else attrs.get(DECLARED_ATTR_KEY)
    declared_norm = normalize_adjustment(raw_declared)
    if declared_norm in (FORWARD, BACKWARD, NONE):
        return declared_norm
    return SOURCE_ADJUSTMENT.get(str(data_source or "").strip(), UNKNOWN)


def current_policy() -> str:
    """当前写入策略；非法值回落到安全的 ``guard``。"""
    value = (os.getenv(POLICY_ENV) or POLICY_GUARD).strip().lower()
    return value if value in VALID_POLICIES else POLICY_GUARD


def is_conflict(existing: Any, incoming: Any) -> bool:
    """判断一次覆盖是否属于「已确认的跨口径覆盖」。

    - ``existing`` 为 NULL / ``unknown``：存量行尚未标记，允许覆盖并顺带打标，
      这是对历史数据的自然修复，不是引入新的混合。
    - ``incoming`` 为 ``unknown``：无法判定新数据口径，不硬拦截（避免未知源
      导致整条序列断更），但会由 ``save_daily_data`` 记录告警。
    - 两侧都是明确口径且不同：返回 True，由 ``guard`` 策略拒绝覆盖。
    """
    existing_norm = normalize_adjustment(existing)
    incoming_norm = normalize_adjustment(incoming)
    if existing_norm == UNKNOWN or incoming_norm == UNKNOWN:
        return False
    return existing_norm != incoming_norm


# --------------------------------------------------------------------------
# 读路径：单一口径窗口
# --------------------------------------------------------------------------

READ_POLICY_ENV = "STOCK_DAILY_READ_ADJUSTMENT_POLICY"
READ_POLICY_GUARD = "guard"   # 默认：收益/指标只读单一口径窗口
READ_POLICY_OFF = "off"       # 应急：恢复改动前「不过滤、不拦截」行为
VALID_READ_POLICIES: FrozenSet[str] = frozenset(
    {READ_POLICY_GUARD, READ_POLICY_OFF}
)

_MISSING = object()


def current_read_policy() -> str:
    """当前读策略；非法值回落到安全的 ``guard``。"""
    value = (os.getenv(READ_POLICY_ENV) or READ_POLICY_GUARD).strip().lower()
    return value if value in VALID_READ_POLICIES else READ_POLICY_GUARD


def assess_window_adjustment(bars: Any) -> Dict[str, Any]:
    """评估一段日线窗口的复权口径一致性。

    ``applicable=False`` 表示窗口内所有对象都不带 ``price_adjustment`` 字段
    （未迁移的旧库 / 既有测试 fake bar），此时一律不拦截，保持旧行为。
    """
    seen_field = False
    known = set()
    for bar in bars or []:
        raw = getattr(bar, ATTR_KEY, _MISSING)
        if raw is _MISSING:
            continue
        seen_field = True
        normalized = normalize_adjustment(raw)
        if normalized != UNKNOWN:
            known.add(normalized)
    if not seen_field:
        return {
            "applicable": False,
            "mixed": False,
            "adjustment": None,
            "adjustments": [],
            "unknown_only": False,
        }
    adjustments = sorted(known)
    return {
        "applicable": True,
        "mixed": len(adjustments) > 1,
        "adjustment": adjustments[0] if len(adjustments) == 1 else None,
        "adjustments": adjustments,
        "unknown_only": len(adjustments) == 0,
    }


def assess_window_batches(bars: Any) -> Dict[str, Any]:
    """A4: check whether a window spans more than one ingestion batch.

    Purely diagnostic for now: unlike adjustment conflicts, a mixed batch
    does not invalidate OHLC arithmetic, so no bar is dropped. It matters for
    reproducibility (A2 evidence) and for detecting partial re-ingestion.
    """
    seen_field = False
    batches: set[str] = set()
    unlabelled = 0
    for bar in bars or []:
        raw = getattr(bar, BATCH_ATTR_KEY, _MISSING)
        if raw is _MISSING:
            continue
        seen_field = True
        if raw:
            batches.add(str(raw))
        else:
            unlabelled += 1
    ordered = sorted(batches)
    return {
        "applicable": seen_field,
        "mixed": len(ordered) > 1,
        "batch_ids": ordered,
        "distinct_batches": len(ordered),
        "unlabelled_bars": unlabelled,
    }


def read_adjustment_for_anchor(anchor_bar: Any) -> Optional[str]:
    """收益窗口应使用的单一口径，由锚点 bar 自身决定（不猜测默认口径）。

    返回 ``None`` 时调用方不传过滤参数：兼容未迁移旧库、无标记的 fake bar，
    以及 ``off`` 应急策略。
    """
    if current_read_policy() != READ_POLICY_GUARD:
        return None
    normalized = normalize_adjustment(getattr(anchor_bar, ATTR_KEY, None))
    return normalized if normalized in (FORWARD, BACKWARD, NONE) else None


def select_consistent_bars(bars: Any) -> Tuple[List[Any], Dict[str, Any]]:
    """指标读路径：mixed 窗口收敛到最新一根明确口径 bar 所属的单一口径。

    不按数量投票、不猜「应该」用哪种复权——只用序列自身最新的明确标记。
    返回 ``(bars, info)``；``off`` 策略或无法判定口径时原样返回。
    """
    sequence = list(bars or [])
    info: Dict[str, Any] = {
        "mixed": False,
        "adjustment": None,
        "dropped": 0,
        "applicable": False,
        "adjustments": [],
    }
    # A4: batch provenance travels with the same info object on every
    # return path (no filtering, no numeric change).
    batch_info = assess_window_batches(sequence)
    info.update(
        batch_ids=batch_info["batch_ids"],
        mixed_batches=batch_info["mixed"],
        distinct_batches=batch_info["distinct_batches"],
        batch_assessment=batch_info,
    )
    if current_read_policy() != READ_POLICY_GUARD:
        return sequence, info

    assessment = assess_window_adjustment(sequence)
    info["applicable"] = assessment["applicable"]
    info["adjustments"] = assessment["adjustments"]
    if not assessment["applicable"] or not assessment["mixed"]:
        return sequence, info

    target: Optional[str] = None
    for bar in reversed(sequence):
        normalized = normalize_adjustment(getattr(bar, ATTR_KEY, None))
        if normalized in (FORWARD, BACKWARD, NONE):
            target = normalized
            break
    if target is None:
        return sequence, info

    kept = [
        bar for bar in sequence
        if getattr(bar, ATTR_KEY, None) is not None
        and normalize_adjustment(getattr(bar, ATTR_KEY, None)) == target
    ]
    info.update(
        mixed=True,
        adjustment=target,
        dropped=len(sequence) - len(kept),
    )
    return kept, info
