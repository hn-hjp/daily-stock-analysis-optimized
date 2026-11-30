# -*- coding: utf-8 -*-
"""
===================================
市场看板 · 数据聚合服务
===================================

移植自 tick-stock-panel（shy3130/tick-stock-panel）的
``backend/app/services/market_overview_builder.py``：把「全市场当日快照」
装配成看板所需的单一聚合载荷（指数 / 涨跌广度 / 成交额 / 涨跌分布 /
涨停梯队 / 趋势 / 活跃度 / 情绪雷达 / 四大榜单 / 概念与行业热度）。

与上游数据层的差异（同一份口径，不同数据来源）：

  * 上游读本地 Polars 日线库（kline_daily / enriched）；DSA 没有全市场日线，
    因此快照改用腾讯批量行情（一次 600 只，含涨跌幅 / 成交额 / 换手率 /
    量比 / 涨跌停价），全市场约 10 个请求、3~5 秒完成；
  * 涨停梯队（连板数）取东方财富涨停股池 / 炸板股池 / 跌停股池；
  * 概念 / 行业热度取新浪板块行情（东财 push2 系列在本机网络不可达）；
  * 趋势强度（MA5/20/60、60 日新高新低）取看板自建的本地日线档案
    （见 ``dashboard_history``），未就绪时按降级口径返回。

字段口径与上游一致：``change_pct`` 统一为**小数**（0.0123 表示 +1.23%），
``up_pct / down_pct / seal_rate`` 等比例为**百分数**。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Any

import requests

from src.config import get_config
from src.services import dashboard_emotion as emotion_score
from src.services import dashboard_history as history
from src.services.dashboard_universe import load_universe

logger = logging.getLogger(__name__)

# 核心指数（与上游 index_const 同口径）
CORE_INDEXES: tuple[tuple[str, str], ...] = (
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("sh000016", "上证50"),
    ("sh000300", "沪深300"),
)

TX_BATCH = 600
TX_URL = "https://qt.gtimg.cn/q={query}"
TX_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
EM_POOL_URL = "https://push2ex.eastmoney.com/{path}"
EM_POOL_PARAMS = {
    "ut": "7eea3edcaed734bea9cbfc24409ed989",
    "dpt": "wz.ztzt",
    "Pageindex": "0",
    "pagesize": "10000",
}
EM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/ztb/detail",
}

_CACHE_TTL = 60.0
_SECTOR_TTL = 300.0
_cache: dict[str, Any] = {}
_cache_ts: dict[str, float] = {}
_cache_lock = threading.Lock()
_build_lock = threading.Lock()

_settings_lock = threading.Lock()

_PCT_BANDS: tuple[tuple[str, float | None, float | None], ...] = (
    ("<-5%", None, -0.05),
    ("-5~-3%", -0.05, -0.03),
    ("-3~-1%", -0.03, -0.01),
    ("-1~0%", -0.01, 0.0),
    ("0~1%", 0.0, 0.01),
    ("1~3%", 0.01, 0.03),
    ("3~5%", 0.03, 0.05),
    (">5%", 0.05, None),
)


# ---------------------------------------------------------------- 工具

def _finite(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _board(symbol: str) -> str:
    if symbol.endswith(".BJ"):
        return "北交所"
    code = symbol[:6]
    if code.startswith(("300", "301", "302")):
        return "创业板"
    if code.startswith(("688", "689")):
        return "科创板"
    if symbol.endswith(".SH"):
        return "沪主板"
    if symbol.endswith(".SZ"):
        return "深主板"
    return "其他"


def _is_trading_hours(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    t = now.time()
    return (dtime(9, 30) <= t <= dtime(11, 30)) or (dtime(13, 0) <= t <= dtime(15, 0))


def _latest_trade_date(now: datetime | None = None) -> str:
    """兜底：本机时钟不可靠时，回退到最近一个工作日。"""
    now = now or datetime.now()
    d = now.date()
    while d.weekday() >= 5:
        d = d.fromordinal(d.toordinal() - 1)
    return d.isoformat()


def _quote_datetime(text: str | None) -> datetime | None:
    """腾讯行情时间戳 20261130131836 → datetime。"""
    if not text or len(text) < 14:
        return None
    try:
        return datetime(
            int(text[0:4]), int(text[4:6]), int(text[6:8]),
            int(text[8:10]), int(text[10:12]), int(text[12:14]),
        )
    except ValueError:
        return None


def _in_session(dt: datetime | None) -> bool:
    if dt is None or dt.weekday() >= 5:
        return False
    t = dt.time()
    return (dtime(9, 30) <= t <= dtime(11, 30)) or (dtime(13, 0) <= t <= dtime(15, 0))


# ---------------------------------------------------------------- 设置

def _settings_path() -> Path:
    data_dir = Path(get_config().database_path).expanduser().parent
    return data_dir / "dashboard_settings.json"


def load_settings() -> dict:
    path = _settings_path()
    try:
        if path.is_file():
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dashboard] 设置读取失败: %s", exc)
    return {}


def save_settings(patch: dict) -> dict:
    with _settings_lock:
        current = load_settings()
        current.update(patch or {})
        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current


def emotion_config() -> dict:
    return load_settings().get("emotion_config") or {}


def emotion_public_config() -> dict:
    return emotion_score.public_config(emotion_config())


def save_emotion_config(config: dict) -> dict:
    save_settings({"emotion_config": config or {}})
    return emotion_public_config()


# ---------------------------------------------------------------- 腾讯行情

def _tencent_request(tx_symbols: list[str]) -> str:
    resp = requests.get(TX_URL.format(query=",".join(tx_symbols)), timeout=12, headers=TX_HEADERS)
    resp.raise_for_status()
    resp.encoding = "gbk"
    return resp.text


def _symbol_from_code(code: str) -> str | None:
    """按代码段推断交易所后缀（用于行情文本兜底解析）。"""
    if not code.isdigit() or len(code) != 6:
        return None
    if code.startswith(("920", "92", "8", "4")):
        return f"{code}.BJ"
    if code.startswith(("900", "200")):
        return None  # B 股，不计入 A 股广度
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("0", "3")):
        return f"{code}.SZ"
    return None


def _parse_tencent_quotes(text: str, symbol_of=None) -> list[dict]:
    """把腾讯批量行情文本解析为看板快照行。

    ``symbol_of(code)`` 可注入精确的 symbol 解析（个股用标的池字典）；
    解析失败时回退到代码段推断。
    """
    out: list[dict] = []
    for line in text.splitlines():
        if '="' not in line:
            continue
        try:
            body = line.split('="', 1)[1].rstrip('";')
            parts = body.split("~")
            if len(parts) < 50:
                continue
            name = parts[1].strip()
            code = parts[2].strip()
            if not code.isdigit() or len(code) != 6:
                continue
            symbol = (symbol_of(code) if symbol_of else None) or _symbol_from_code(code)
            if not symbol:
                continue
            price = _finite(parts[3])
            prev_close = _finite(parts[4])
            if not price or not prev_close or price <= 0 or prev_close <= 0:
                continue
            amount_wan = _finite(parts[37]) or 0.0
            volume_hand = _finite(parts[36]) or 0.0
            pct_raw = _finite(parts[32])
            if amount_wan <= 0 and (pct_raw is None or abs(pct_raw) < 1e-9):
                # 停牌 / 无成交
                continue
            limit_up = _finite(parts[47]) or 0.0
            limit_down = _finite(parts[48]) or 0.0
            out.append({
                "symbol": symbol,
                "name": name,
                "close": price,
                "prev_close": prev_close,
                "change_pct": (pct_raw or 0.0) / 100.0,
                "amount": amount_wan * 1e4,
                "volume": volume_hand * 100,
                "turnover_rate": _finite(parts[38]),
                "vol_ratio_5d": _finite(parts[49]),
                "float_market_cap": (_finite(parts[44]) or 0.0) * 1e8,
                "limit_up_price": limit_up,
                "limit_down_price": limit_down,
                "is_limit_up": bool(limit_up > 0 and abs(price - limit_up) <= 0.011),
                "is_limit_down": bool(limit_down > 0 and abs(price - limit_down) <= 0.011),
                "quote_ts": parts[30] if len(parts) > 30 else "",
            })
        except Exception:  # noqa: BLE001 - 单行脏数据不影响整体
            continue
    return out


def fetch_spot_rows() -> tuple[list[dict], datetime | None]:
    universe = load_universe()
    if not universe:
        return [], None
    code_map = {item["code"]: item["symbol"] for item in universe}
    batches = []
    for start in range(0, len(universe), TX_BATCH):
        batches.append([item["tx_symbol"] for item in universe[start:start + TX_BATCH]])

    results: list[list[dict]] = []
    errors: list[str] = []

    def _run(symbols: list[str]) -> None:
        try:
            results.append(_parse_tencent_quotes(_tencent_request(symbols), symbol_of=code_map.get))
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    threads = [threading.Thread(target=_run, args=(batch,), daemon=True) for batch in batches]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=25)

    if errors:
        logger.warning("[dashboard] 腾讯行情部分批次失败(%s): %s", len(errors), errors[:2])

    rows: list[dict] = []
    seen: set[str] = set()
    for chunk in results:
        for row in chunk:
            if row["symbol"] in seen:
                continue
            seen.add(row["symbol"])
            rows.append(row)

    data_dt = max(
        (dt for dt in (_quote_datetime(r.get("quote_ts")) for r in rows) if dt is not None),
        default=None,
    )
    return rows, data_dt


def fetch_index_quotes() -> list[dict]:
    """核心指数实时行情：优先同花顺扶摇（官方指数快照），失败回退腾讯。

    扶摇指数快照字段与个股快照同构（last_price / price_change_ratio_pct /
    price_change），``change_pct`` 已是百分数，无需换算。
    """
    fuyao_items = _fuyao_index_quotes()
    if fuyao_items:
        return fuyao_items
    symbols = [code for code, _ in CORE_INDEXES]
    index_map = {code[2:]: code for code, _ in CORE_INDEXES}
    try:
        parsed = _parse_tencent_quotes(_tencent_request(symbols), symbol_of=index_map.get)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dashboard] 指数行情失败: %s", exc)
        parsed = []
    by_code = {item["symbol"][-6:]: item for item in parsed}
    out: list[dict] = []
    for code, name in CORE_INDEXES:
        item = by_code.get(code[2:])
        if not item:
            out.append({"symbol": code, "name": name, "last_price": None, "change_pct": None, "change_amount": None})
            continue
        out.append({
            "symbol": code,
            "name": name,
            "last_price": item["close"],
            "change_pct": (item["change_pct"] or 0.0) * 100.0,
            "change_amount": item["close"] - item["prev_close"],
        })
    return out


_FUYAO_INDEX_TTL = 10.0


def _fuyao_index_quotes() -> list[dict]:
    """同花顺扶摇核心指数快照（10s 缓存）。未配置 Key 或调用失败返回 []。"""
    cache_key = "fuyao:index"
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached is not None and (now - _cache_ts.get(cache_key, 0)) < _FUYAO_INDEX_TTL:
            return cached

    cfg = get_config()
    api_key = (getattr(cfg, "fuyao_api_key", None) or "").strip()
    if not api_key:
        return []
    mapping = {
        f"{code[2:]}.{code[:2].upper()}": (code, name) for code, name in CORE_INDEXES
    }
    rows: list[dict] = []
    try:
        from data_provider.fuyao_client import FuyaoClient

        client = FuyaoClient(
            api_key=api_key,
            base_url=getattr(cfg, "fuyao_base_url", "https://fuyao.aicubes.cn"),
            timeout=8.0,
        )
        try:
            items, _ts = client.index_snapshot(list(mapping.keys()))
        finally:
            client.close()
        by_code = {}
        for item in items:
            thscode = str(item.get("thscode") or "")
            if thscode in mapping:
                by_code[mapping[thscode][0]] = item
        for code, name in CORE_INDEXES:
            item = by_code.get(code)
            if not item:
                rows.append({"symbol": code, "name": name, "last_price": None,
                             "change_pct": None, "change_amount": None, "source": "fuyao"})
                continue
            rows.append({
                "symbol": code,
                "name": name,
                "last_price": _finite(item.get("last_price")),
                "change_pct": _finite(item.get("price_change_ratio_pct")),
                "change_amount": _finite(item.get("price_change")),
                "source": "fuyao",
            })
    except Exception as exc:  # noqa: BLE001 - 扶摇失败不得阻断看板
        logger.warning("[dashboard] 扶摇指数快照失败，回退腾讯: %s", exc)
        return []

    if not any(row.get("last_price") for row in rows):
        return []
    with _cache_lock:
        _cache[cache_key] = rows
        _cache_ts[cache_key] = now
    return rows


# ---------------------------------------------------------------- 板块热度（新浪）

def _sector_symbol(code: str) -> str:
    code = str(code or "").strip().lower()
    if code.startswith(("sh", "sz", "bj")):
        return f"{code[2:]}.{code[:2].upper()}"
    if code.isdigit():
        return f"{code}.SH" if code.startswith(("6", "9")) else f"{code}.SZ"
    return code.upper()


def _sector_rank(indicator: str) -> dict:
    cache_key = f"sector:{indicator}"
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached is not None and (now - _cache_ts.get(cache_key, 0)) < _SECTOR_TTL:
            return cached

    items: list[dict] = []
    try:
        import akshare as ak

        df = ak.stock_sector_spot(indicator=indicator)
        for _, row in df.iterrows():
            try:
                name = str(row.get("板块") or "").strip()
                avg_raw = _finite(row.get("涨跌幅"))
                if not name or avg_raw is None:
                    continue
                leader_symbol = str(row.get("股票代码") or "").strip()
                items.append({
                    "name": name,
                    "count": int(_finite(row.get("公司家数")) or 0),
                    "avg_pct": avg_raw / 100.0,
                    "up_count": 0,
                    "down_count": 0,
                    "amount": _finite(row.get("总成交额")) or 0.0,
                    "leader": {
                        "symbol": _sector_symbol(leader_symbol),
                        "name": str(row.get("股票名称") or "").strip(),
                        "change_pct": (_finite(row.get("个股-涨跌幅")) or 0.0) / 100.0,
                    },
                })
            except Exception:  # noqa: BLE001
                continue
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dashboard] 板块热度(%s)获取失败: %s", indicator, exc)

    result = {
        "leading": sorted(items, key=lambda x: x["avg_pct"], reverse=True)[:5],
        "lagging": sorted(items, key=lambda x: x["avg_pct"])[:5],
    }
    with _cache_lock:
        _cache[cache_key] = result
        _cache_ts[cache_key] = now
    return result


# ---------------------------------------------------------------- 涨停 / 炸板 / 跌停股池（东财）

def _em_pool(path: str, trade_date: str) -> list[dict]:
    params = dict(EM_POOL_PARAMS, date=trade_date.replace("-", ""), sort="fbt:asc")
    try:
        resp = requests.get(EM_POOL_URL.format(path=path), params=params, timeout=12, headers=EM_HEADERS)
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dashboard] 股池 %s 获取失败: %s", path, exc)
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    pool = data.get("pool") if isinstance(data, dict) else None
    return pool if isinstance(pool, list) else []


def fetch_pools(trade_date: str) -> dict:
    zt = _em_pool("getTopicZTPool", trade_date)
    zb = _em_pool("getTopicZBPool", trade_date)
    dt = _em_pool("getTopicDTPool", trade_date)
    return {"zt": zt, "zb": zb, "dt": dt}


def _pool_stock(item: dict, boards_key: str = "lbc") -> dict:
    code = str(item.get("c") or "")
    market = item.get("m")
    prefix = "SH" if market == 1 else "SZ" if market == 0 else "BJ"
    return {
        "symbol": f"{code}.{prefix}",
        "name": str(item.get("n") or ""),
        "amount": _finite(item.get("amount")) or 0.0,
        "boards": int(_finite(item.get(boards_key)) or 0),
        "industry": str(item.get("hybk") or ""),
    }


# ---------------------------------------------------------------- 主装配

def _pct_band_rows(values: list[float]) -> list[dict]:
    total = len(values) or 1
    out = []
    for label, low, high in _PCT_BANDS:
        count = 0
        for v in values:
            if low is None and v < high:
                count += 1
            elif high is None and v >= low:
                count += 1
            elif low is not None and high is not None and low <= v < high:
                count += 1
        out.append({"label": label, "count": count, "pct": count / total * 100})
    return out


def _top_rows(rows: list[dict], key: str, descending: bool, limit: int = 8) -> list[dict]:
    filtered = [r for r in rows if _finite(r.get(key)) is not None]
    filtered.sort(key=lambda r: _finite(r.get(key)) or 0, reverse=descending)
    return [
        {
            "symbol": r["symbol"],
            "name": r["name"],
            "close": _finite(r.get("close")),
            "change_pct": _finite(r.get("change_pct")),
            "amount": _finite(r.get("amount")),
            "turnover_rate": _finite(r.get("turnover_rate")),
            "board": _board(r["symbol"]),
        }
        for r in filtered[:limit]
    ]


def _monitor_summary() -> dict:
    """实时监控摘要（供看板头部展示）；监控未启动时返回 enabled=false。"""
    try:
        from src.services.realtime_monitor_service import get_monitor

        status = get_monitor().status()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[dashboard] 实时监控状态不可用: %s", exc)
        return {"enabled": False, "running": False}
    return {
        "enabled": bool(status.get("enabled")),
        "running": bool(status.get("running")),
        "phase": status.get("phase"),
        "interval_seconds": status.get("interval_seconds"),
        "last_poll_at": status.get("last_poll_at"),
        "last_latency_ms": status.get("last_latency_ms"),
        "count": status.get("count"),
        "total": status.get("total"),
        "polls": status.get("polls"),
        "errors": status.get("errors"),
        "last_error": status.get("last_error"),
        "source": status.get("source"),
    }


def _build(refresh: bool) -> dict:
    rows, data_dt = fetch_spot_rows()
    if not rows:
        raise RuntimeError("全市场行情为空（腾讯接口不可用）")

    as_of = (data_dt.date().isoformat() if data_dt else _latest_trade_date())
    indices = fetch_index_quotes()
    pools = fetch_pools(as_of)

    total = len(rows)
    up = sum(1 for r in rows if (r["change_pct"] or 0) > 0)
    down = sum(1 for r in rows if (r["change_pct"] or 0) < 0)
    flat = max(0, total - up - down)
    up_pct = up / total * 100 if total else 0.0
    down_pct = down / total * 100 if total else 0.0

    amounts = [r["amount"] or 0.0 for r in rows]
    total_amount = sum(amounts)
    avg_amount = total_amount / total if total else 0.0

    pct_values = [r["change_pct"] for r in rows if r["change_pct"] is not None]
    avg_pct = sum(pct_values) / len(pct_values) if pct_values else 0.0
    median_pct = sorted(pct_values)[len(pct_values) // 2] if pct_values else 0.0
    strong_up = sum(1 for v in pct_values if v >= 0.03)
    strong_down = sum(1 for v in pct_values if v <= -0.03)

    limit_up = sum(1 for r in rows if r["is_limit_up"])
    limit_down = sum(1 for r in rows if r["is_limit_down"])
    broken = len(pools["zb"]) if pools["zb"] else 0
    max_boards = max([int(_finite(item.get("lbc")) or 0) for item in pools["zt"]], default=0)
    if not pools["zt"] and limit_up:
        max_boards = 1
    seal_rate = limit_up / (limit_up + broken) * 100 if (limit_up + broken) else 0.0

    # 涨停梯队：按连板数分组，组内按成交额取前 5
    tiers_stocks: dict[int, list[dict]] = {}
    for item in pools["zt"]:
        stock = _pool_stock(item)
        if not stock["symbol"] or not stock["boards"]:
            continue
        tiers_stocks.setdefault(stock["boards"], []).append(stock)
    tiers = [
        {
            "boards": boards,
            "count": len(stocks),
            "stocks": sorted(stocks, key=lambda s: s["amount"], reverse=True)[:5],
        }
        for boards, stocks in sorted(tiers_stocks.items(), key=lambda kv: -kv[0])
    ]

    # 趋势强度（本地档案，未就绪时降级为 0）
    try:
        trend = history.trend_metrics()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dashboard] 趋势指标计算失败: %s", exc)
        trend = {"available": False, "days": 0, "needed": 60}

    turnovers = [r["turnover_rate"] for r in rows if r["turnover_rate"] is not None]
    avg_turnover = sum(turnovers) / len(turnovers) if turnovers else 0.0
    high_turnover = sum(1 for v in turnovers if v >= 5)
    vol_ratios = [r["vol_ratio_5d"] for r in rows if r["vol_ratio_5d"] is not None]
    avg_vol_ratio = sum(vol_ratios) / len(vol_ratios) if vol_ratios else 1.0
    high_vol_ratio = sum(1 for v in vol_ratios if v >= 1.5)
    high_vol_pct = high_vol_ratio / total * 100 if total else 0.0

    boards_map: dict[str, dict] = {}
    for r in rows:
        tag = _board(r["symbol"])
        item = boards_map.setdefault(tag, {"board": tag, "count": 0, "up": 0, "down": 0, "amount": 0.0})
        item["count"] += 1
        change = r["change_pct"] or 0.0
        if change > 0:
            item["up"] += 1
        elif change < 0:
            item["down"] += 1
        item["amount"] += r["amount"] or 0.0
    boards = sorted(boards_map.values(), key=lambda x: x["amount"], reverse=True)
    for b in boards:
        b["up_pct"] = b["up"] / (b["count"] or 1) * 100

    concept_rank = _sector_rank("概念")
    industry_rank = _sector_rank("行业")

    index_changes = [item["change_pct"] for item in indices if item.get("change_pct") is not None]
    avg_index_pct = sum(index_changes) / len(index_changes) if index_changes else 0.0

    strong_diff_pct = (strong_up - strong_down) / total * 100 if total else 0.0
    strong_down_pct = strong_down / total * 100 if total else 0.0
    tier2_count = sum(t["count"] for t in tiers if t["boards"] >= 2)
    mainline_items = [*concept_rank["leading"][:3], *industry_rank["leading"][:3]]
    mainline_avg = max([_finite(item.get("avg_pct")) or 0.0 for item in mainline_items], default=0.0)
    mainline_cover_pct = max(
        [(_finite(item.get("count")) or 0) / total * 100 for item in mainline_items], default=0.0
    ) if total else 0.0

    metrics = {
        "avg_index_pct": avg_index_pct,
        "up_pct": up_pct,
        "avg_pct": avg_pct,
        "median_pct": median_pct,
        "strong_diff_pct": strong_diff_pct,
        "avg_vol_ratio": avg_vol_ratio,
        "high_vol_pct": high_vol_pct,
        "limit_up": limit_up,
        "seal_rate": seal_rate,
        "max_boards": max_boards,
        "tier2_count": tier2_count,
        "down_pct": down_pct,
        "strong_down_pct": strong_down_pct,
    }
    if mainline_items:
        metrics["mainline_avg"] = mainline_avg
        metrics["mainline_cover_pct"] = mainline_cover_pct

    emotion = emotion_score.compute(metrics, emotion_config())

    data_time = data_dt.strftime("%Y-%m-%d %H:%M:%S") if data_dt else datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    trading = _in_session(data_dt)
    monitor_info = _monitor_summary()
    index_source = indices[0].get("source") if indices else None
    return _json_safe({
        "as_of": as_of,
        "data_time": data_time,
        "quote_status": {
            "enabled": True,
            "running": trading,
            "quote_age_ms": 0,
            "is_trading_hours": trading,
            "mode": "full_market",
            "source": ("同花顺扶摇（指数/实时监控）+ 腾讯行情（个股广度）"
                       if index_source == "fuyao" else "腾讯行情"),
            "watchlist_symbol_count": total,
            "monitor": monitor_info,
        },
        "indices": indices,
        "breadth": {
            "total": total,
            "up": up,
            "down": down,
            "flat": flat,
            "up_pct": up_pct,
            "down_pct": down_pct,
            "avg_pct": avg_pct,
            "median_pct": median_pct,
            "strong_up": strong_up,
            "strong_down": strong_down,
        },
        "amount": {"total": total_amount, "avg": avg_amount},
        "boards": boards,
        "limit": {
            "limit_up": limit_up,
            "broken": broken,
            "failed": 0,
            "limit_down": limit_down,
            "max_boards": max_boards,
            "seal_rate": seal_rate,
            "tiers": tiers,
            "sealed_ready": False,
            "fake_up": 0,
            "fake_down": 0,
            "source": "腾讯涨跌停价 + 东财股池",
        },
        "distribution": _pct_band_rows(pct_values),
        "trend": {
            "above_ma5": trend.get("above_ma5", 0),
            "above_ma20": trend.get("above_ma20", 0),
            "above_ma60": trend.get("above_ma60", 0),
            "above_ma5_pct": trend.get("above_ma5_pct", 0.0),
            "above_ma20_pct": trend.get("above_ma20_pct", 0.0),
            "above_ma60_pct": trend.get("above_ma60_pct", 0.0),
            "new_high": trend.get("new_high", 0),
            "new_low": trend.get("new_low", 0),
            "history_ready": bool(trend.get("available")),
            "history_days": trend.get("days", 0),
            "history_needed": trend.get("needed", 60),
            "history_counted": trend.get("counted", 0),
        },
        "activity": {
            "avg_turnover": avg_turnover,
            "high_turnover": high_turnover,
            "high_vol_ratio": high_vol_ratio,
            "high_vol_pct": high_vol_pct,
            "vol_ratio": avg_vol_ratio,
        },
        "radar": emotion["radar"],
        "emotion": {
            "score": emotion["score"],
            "label": emotion["label"],
            "dimensions": emotion["dimensions"],
            "thresholds": emotion["thresholds"],
        },
        "top_gainers": _top_rows(rows, "change_pct", True),
        "top_losers": _top_rows(rows, "change_pct", False),
        "turnover_leaders": _top_rows(rows, "amount", True),
        "active_leaders": _top_rows(rows, "turnover_rate", True),
        "concept_rank": concept_rank,
        "industry_rank": industry_rank,
        "tiers_raw": [
            {"boards": boards, "count": len(stocks)}
            for boards, stocks in sorted(tiers_stocks.items(), key=lambda kv: -kv[0])
        ],
    })


def build_overview(refresh: bool = False) -> dict:
    """带缓存（60s）与单飞的市场看板载荷。"""
    cache_key = "overview"
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(cache_key)
        if not refresh and cached is not None and (now - _cache_ts.get(cache_key, 0)) < _CACHE_TTL:
            return cached

    with _build_lock:
        with _cache_lock:
            cached = _cache.get(cache_key)
            if not refresh and cached is not None and (time.monotonic() - _cache_ts.get(cache_key, 0)) < _CACHE_TTL:
                return cached
        started = time.monotonic()
        payload = _build(refresh)
        with _cache_lock:
            _cache[cache_key] = payload
            _cache_ts[cache_key] = time.monotonic()
        logger.info(
            "[dashboard] 看板载荷构建完成 %.2fs (as_of=%s)",
            time.monotonic() - started, payload.get("as_of"),
        )
        return payload


def invalidate_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _cache_ts.clear()
