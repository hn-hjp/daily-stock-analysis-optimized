# -*- coding: utf-8 -*-
# Derived from AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf.
# Licensed under Apache-2.0 and modified for daily_stock_analysis.
"""Market snapshot fetcher.

Fetches full-market real-time snapshots for screening.
This is separate from single-stock realtime quotes.
"""

import logging
import json
import os
import random
import threading
import time
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
from data_provider.http_session import requests_compat as requests  # 共享连接池 + requests 兼容
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from data_provider.tushare_fetcher import (
    TUSHARE_PERMISSION_COOLDOWN_SECONDS,
    _build_tushare_token_scope,
    is_tushare_permission_error,
)
from src.services.screening.source_guard import call_with_timeout, parse_source_timeout_seconds

logger = logging.getLogger(__name__)

_SNAPSHOT_CACHE_VERSION = 1
_DEFAULT_TUSHARE_HTTP_URL = "http://api.waditu.com"
_EM_REQUEST_MIN_INTERVAL_SECONDS = 1.0
_EM_REQUEST_JITTER_SECONDS = 0.3
_SOURCE_HEALTH_FAILURE_THRESHOLD = 3
_SOURCE_HEALTH_COOLDOWN_SECONDS = 5 * 60
_SNAPSHOT_CALL_TIMEOUT_SECONDS = 60.0
_EM_SESSION: requests.Session | None = None
_EM_LAST_REQUEST_AT = 0.0
_EM_LOCK = threading.Lock()
_SOURCE_HEALTH: dict[str, dict[str, object]] = {}
_SOURCE_HEALTH_LOCK = threading.Lock()


def fetch_cn_snapshot(source: str = "efinance") -> pd.DataFrame:
    """Fetch A-share full-market snapshot.

    Returns a DataFrame with columns:
        code, name, price, change_pct, amount, total_mv, circ_mv,
        pe_ratio, pb_ratio, volume_ratio, turnover_rate

    Raises RuntimeError if the source is unavailable.
    """
    if source == "sina":
        return _call_snapshot_wrapper(_fetch_sina, source=source)
    elif source == "efinance":
        return _call_snapshot_wrapper(_fetch_efinance, source=source)
    elif source == "akshare_em":
        return _call_snapshot_wrapper(_fetch_akshare_em, source=source)
    elif source == "em_datacenter":
        return _call_snapshot_wrapper(_fetch_em_datacenter, source=source)
    elif source == "tushare":
        return _call_snapshot_wrapper(_fetch_tushare, source=source)
    elif source == "fuyao":
        return _call_snapshot_wrapper(_fetch_fuyao, source=source)
    else:
        raise ValueError(f"Unknown snapshot source: {source}")


def fetch_snapshot_with_fallback(
    sources: list[str],
    *,
    required_columns: list[str] | None = None,
    fallback_snapshot_path: str | Path | None = None,
    fallback_max_age_hours: float | None = None,
    cache_ttl_seconds: float = 0.0,
    market: str = "cn",
) -> pd.DataFrame:
    """Try live sources, optionally falling back to the last-good snapshot."""
    if market == "us":
        return _fetch_us_snapshot_with_fallback(required_columns)

    errors = []
    required = required_columns or []
    if cache_ttl_seconds > 0:
        cached = _read_last_good_snapshot(
            fallback_snapshot_path,
            required_columns=required,
            source_errors=[],
            max_age_hours=cache_ttl_seconds / 3600.0,
            fresh=True,
            requested_snapshot_sources=sources,
        )
        if cached is not None:
            return cached

    for source in sources:
        disabled_reason = _source_disabled_reason(source)
        if disabled_reason:
            errors.append(f"{source}: {disabled_reason}")
            continue
        try:
            df = fetch_cn_snapshot(source)
            if not df.empty:
                missing = _missing_required_columns(df, required)
                if missing and source == "fuyao":
                    # 扶摇快照不含 PE/PB/市值等估值列。逐列回退会白白换成慢源
                    # （实测 sina 全市场抓取数十秒），因此先用 last-good 快照缓存
                    # 里的估值列按 code 补齐：价格/涨跌/成交额仍是扶摇实时值，
                    # 仅估值列沿用日频缓存（24h 内有效）。
                    df = _merge_valuation_from_cache(df, fallback_snapshot_path, missing)
                    missing = _missing_required_columns(df, required)
                if missing:
                    error = f"missing required columns {','.join(missing)}"
                    errors.append(f"{source}: {error}")
                    _record_source_failure(source, error)
                    continue
                df.attrs.setdefault("snapshot_source", source)
                df.attrs["source_errors"] = list(errors)
                df.attrs["fallback_used"] = False
                df.attrs["stale"] = False
                df.attrs["stale_age_hours"] = None
                _write_last_good_snapshot(
                    fallback_snapshot_path,
                    df,
                    source_priority=sources,
                )
                _record_source_success(source, rows=len(df))
                logger.info("Snapshot fetched from %s: %d rows", source, len(df))
                return df
            errors.append(f"{source}: returned empty data")
            _record_source_failure(source, "returned empty data")
        except Exception as e:
            errors.append(f"{source}: {e}")
            _record_source_failure(source, e)
            logger.warning("Snapshot source %s failed: %s", source, e)

    cached = _read_last_good_snapshot(
        fallback_snapshot_path,
        required_columns=required,
        source_errors=errors,
        max_age_hours=fallback_max_age_hours,
    )
    if cached is not None:
        return cached

    raise RuntimeError(f"All snapshot sources failed: {'; '.join(errors)}")


def _fetch_us_snapshot_with_fallback(
    required_columns: list[str] | None = None,
) -> pd.DataFrame:
    """Fetch US equity snapshot via yfinance adapter."""
    from src.services.screening.snapshot_us import fetch_us_snapshot

    df = fetch_us_snapshot()
    missing = _missing_required_columns(df, required_columns or [])
    if missing:
        logger.warning("US snapshot missing columns: %s", ",".join(missing))
    return df


def _missing_required_columns(df: pd.DataFrame, required_columns: list[str]) -> list[str]:
    missing: list[str] = []
    for col in required_columns:
        if col not in df.columns:
            missing.append(col)
            continue
        if df[col].dropna().empty:
            missing.append(col)
    return missing


def _call_snapshot_wrapper(fetcher, *, source: str) -> pd.DataFrame:
    return call_with_timeout(
        fetcher,
        timeout_sec=_snapshot_call_timeout_seconds(),
        label=f"snapshot source {source}",
    )


def _snapshot_call_timeout_seconds() -> float | None:
    return parse_source_timeout_seconds(
        "SCREENING_SNAPSHOT_CALL_TIMEOUT_SEC",
        default=_SNAPSHOT_CALL_TIMEOUT_SECONDS,
    )


def _current_tushare_scope() -> tuple[str, str] | None:
    token = (
        os.getenv("TUSHARE_TOKEN", "").strip()
        or os.getenv("TUSHARE_API_TOKEN", "").strip()
    )
    http_url = (
        os.getenv("TUSHARE_API_URL", "").strip()
        or os.getenv("TUSHARE_HTTP_URL", "").strip()
        or _DEFAULT_TUSHARE_HTTP_URL
    )
    return _build_tushare_token_scope(token, http_url)


def _refresh_permission_cooldown_locked(source: str, state: dict[str, object]) -> None:
    if source == "tushare" and state.get("disabled_by_permission"):
        if state.get("disabled_token_scope") != _current_tushare_scope():
            state["disabled_until"] = 0.0
            state["disabled_by_permission"] = False
            state["disabled_token_scope"] = None


def _source_disabled_reason(source: str) -> str | None:
    now = time.monotonic()
    with _SOURCE_HEALTH_LOCK:
        state = _SOURCE_HEALTH.get(source)
        if not state:
            return None
        _refresh_permission_cooldown_locked(source, state)
        disabled_until = float(state.get("disabled_until", 0.0))
        if disabled_until <= now:
            if disabled_until:
                state["disabled_until"] = 0.0
                state["disabled_by_permission"] = False
                state["disabled_token_scope"] = None
            return None
        if state.get("disabled_by_permission"):
            return f"temporarily disabled for {disabled_until - now:.1f}s due to insufficient Tushare permission/points"
        return f"temporarily disabled for {disabled_until - now:.1f}s after repeated failures"


def _record_source_success(source: str, *, rows: int | None = None) -> None:
    with _SOURCE_HEALTH_LOCK:
        state = _SOURCE_HEALTH.setdefault(source, {"failures": 0.0, "disabled_until": 0.0})
        successes = float(state.get("successes", 0.0)) + 1.0
        state["successes"] = successes
        state["failures"] = 0.0
        state["disabled_until"] = 0.0
        state["disabled_by_permission"] = False
        state["disabled_token_scope"] = None
        state["last_success_at"] = time.time()
        if rows is not None:
            state["last_rows"] = float(rows)
            previous_avg = float(state.get("avg_rows", rows))
            state["avg_rows"] = previous_avg + (float(rows) - previous_avg) / successes


def _record_source_failure(source: str, error: object | None = None) -> None:
    now = time.monotonic()
    permission_denied = (
        source == "tushare"
        and isinstance(error, BaseException)
        and is_tushare_permission_error(error)
    )
    with _SOURCE_HEALTH_LOCK:
        state = _SOURCE_HEALTH.setdefault(source, {"failures": 0.0, "disabled_until": 0.0})
        failures = float(state.get("failures", 0.0)) + 1.0
        state["failures"] = failures
        state["total_failures"] = float(state.get("total_failures", 0.0)) + 1.0
        state["last_failure_at"] = time.time()
        if error is not None:
            state["last_error"] = " ".join(str(error).split())
        if permission_denied:
            state["disabled_until"] = now + float(TUSHARE_PERMISSION_COOLDOWN_SECONDS)
            state["disabled_by_permission"] = True
            state["disabled_token_scope"] = _current_tushare_scope()
        elif failures >= _SOURCE_HEALTH_FAILURE_THRESHOLD:
            state["disabled_until"] = now + _SOURCE_HEALTH_COOLDOWN_SECONDS
            state["disabled_by_permission"] = False
            state["disabled_token_scope"] = None


def snapshot_source_health_snapshot(
    sources: list[str] | tuple[str, ...] | None = None,
) -> dict[str, dict[str, float | bool | str]]:
    """Return in-process snapshot-source health without exposing credentials."""
    now = time.monotonic()
    requested = tuple(sources or tuple(_SOURCE_HEALTH))
    with _SOURCE_HEALTH_LOCK:
        snapshot: dict[str, dict[str, float | bool | str]] = {}
        for source in requested:
            live_state = _SOURCE_HEALTH.get(source)
            if live_state is not None:
                _refresh_permission_cooldown_locked(source, live_state)
            state = dict(live_state or {})
            disabled_until = float(state.get("disabled_until", 0.0))
            cooldown_remaining = max(disabled_until - now, 0.0)
            snapshot[source] = {
                "successes": float(state.get("successes", 0.0)),
                "failures": float(state.get("failures", 0.0)),
                "total_failures": float(state.get("total_failures", 0.0)),
                "last_rows": float(state.get("last_rows", 0.0)),
                "avg_rows": float(state.get("avg_rows", 0.0)),
                "disabled": disabled_until > now,
                "cooldown_remaining_seconds": round(cooldown_remaining, 4),
                "last_success_at": float(state.get("last_success_at", 0.0)),
                "last_failure_at": float(state.get("last_failure_at", 0.0)),
                "last_error": str(state.get("last_error", "")),
            }
    return snapshot


def _write_last_good_snapshot(
    path_like: str | Path | None,
    df: pd.DataFrame,
    *,
    source_priority: list[str] | None = None,
) -> None:
    if path_like is None:
        return
    path = Path(path_like)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": _SNAPSHOT_CACHE_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "metadata": {
                "snapshot_source": str(df.attrs.get("snapshot_source", "")),
                "source_priority": [
                    str(source).strip()
                    for source in (source_priority or [])
                    if str(source).strip()
                ],
                "row_count": int(len(df)),
                "columns": list(df.columns),
            },
            "frame": json.loads(
                df.to_json(orient="split", date_format="iso", force_ascii=False)
            ),
        }
        tmp_path = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(path)
    except Exception as exc:  # noqa: BLE001 - live snapshot should remain usable.
        logger.warning("Failed to write last-good snapshot cache %s: %s", path, exc)


def _read_last_good_snapshot(
    path_like: str | Path | None,
    *,
    required_columns: list[str],
    source_errors: list[str],
    max_age_hours: float | None = None,
    fresh: bool = False,
    requested_snapshot_sources: list[str] | None = None,
) -> pd.DataFrame | None:
    if path_like is None:
        return None
    path = Path(path_like)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("version") != _SNAPSHOT_CACHE_VERSION:
            raise ValueError("unsupported cache version")
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError("missing cache metadata")
        cached_snapshot_source = str(metadata.get("snapshot_source", "")).strip()
        if fresh and requested_snapshot_sources is not None:
            requested_priority = [
                str(source).strip()
                for source in requested_snapshot_sources
                if str(source).strip()
            ]
            cached_priority_raw = metadata.get("source_priority")
            cached_priority = (
                [str(source).strip() for source in cached_priority_raw if str(source).strip()]
                if isinstance(cached_priority_raw, list)
                else []
            )
            if cached_priority:
                if cached_priority != requested_priority:
                    raise ValueError(
                        "cached snapshot priority "
                        f"{','.join(cached_priority)} does not match requested priority "
                        f"{','.join(requested_priority)}"
                    )
            elif not requested_priority or cached_snapshot_source != requested_priority[0]:
                # Legacy cache entries did not persist the configured chain.
                # Reuse them only when their actual provider is still the
                # current primary source; a new live fetch will upgrade the
                # metadata and allow same-chain fallback reuse afterwards.
                raise ValueError(
                    "legacy cached snapshot source "
                    f"{cached_snapshot_source or '<missing>'} does not match requested primary "
                    f"{requested_priority[0] if requested_priority else '<missing>'}"
                )
        frame = payload.get("frame")
        if not isinstance(frame, dict):
            raise ValueError("missing cached frame")
        columns = frame.get("columns")
        data = frame.get("data")
        if not isinstance(columns, list) or not isinstance(data, list):
            raise ValueError("malformed cached frame")
        stale_age_hours = _cache_stale_age_hours(
            stat.st_mtime,
            created_at=str(payload.get("created_at", "")),
        )
        if max_age_hours is not None and max_age_hours >= 0 and stale_age_hours > max_age_hours:
            raise ValueError(
                f"cache stale_age_hours={stale_age_hours:.4g} exceeds max_age_hours={max_age_hours:.4g}"
            )
        cached = pd.DataFrame(data, columns=columns)
        if cached.empty:
            raise ValueError("cached snapshot is empty")
        missing = _missing_required_columns(cached, required_columns)
        if missing:
            raise ValueError(f"missing required columns {','.join(missing)}")
    except Exception as exc:  # noqa: BLE001 - invalid cache should not mask live errors.
        source_errors.append(f"last_good_cache: {exc}")
        return None

    cached.attrs["snapshot_source"] = "last_good_cache"
    cached.attrs["fallback_used"] = not fresh
    cached.attrs["cache_used"] = True
    cached.attrs["stale"] = not fresh
    cached.attrs["stale_age_hours"] = stale_age_hours
    cached.attrs["source_errors"] = list(source_errors)
    cached.attrs["last_good_snapshot_source"] = str(
        metadata.get("snapshot_source", "")
    )
    if isinstance(metadata, dict):
        cached.attrs["last_good_created_at"] = str(payload.get("created_at", ""))
    if fresh:
        logger.info(
            "Using fresh snapshot cache %s: age_hours=%s rows=%d",
            path,
            stale_age_hours,
            len(cached),
        )
    else:
        logger.warning(
            "Using last-good snapshot cache %s after live source failures: %s",
            path,
            "; ".join(source_errors),
        )
    return cached


def _cache_stale_age_hours(mtime: float, *, created_at: str = "") -> float:
    modified = _parse_created_at(created_at) or datetime.fromtimestamp(mtime, tz=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - modified).total_seconds() / 3600.0
    return round(max(age_hours, 0.0), 4)


def _parse_created_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _fetch_efinance() -> pd.DataFrame:
    """Fetch via efinance."""
    import efinance as ef

    df = ef.stock.get_realtime_quotes()
    if df is None or df.empty:
        raise RuntimeError("efinance returned empty data")
    return _normalize(df, source="efinance")


def _fetch_akshare_em() -> pd.DataFrame:
    """Fetch via akshare (eastmoney)."""
    import akshare as ak

    df = ak.stock_zh_a_spot_em()
    if df is None or df.empty:
        raise RuntimeError("akshare returned empty data")
    return _normalize(df, source="akshare_em")


def _fetch_sina() -> pd.DataFrame:
    """Fetch A-share full-market snapshot directly from Sina Finance.

    Sina's market-center endpoint is a lightweight direct HTTP source with PE,
    PB, turnover and market-cap fields. It gives the screening engine another non-wrapper,
    non-Eastmoney-first snapshot option before falling back to Eastmoney-heavy
    sources.
    """
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    page = 1
    # Sina caps this endpoint at 100 rows. Use the cap to reduce full-market
    # pagination round trips without changing the response contract.
    page_size = 100
    all_items = []
    while True:
        resp = requests.get(
            url,
            params={
                "page": page,
                "num": page_size,
                "sort": "symbol",
                "asc": 1,
                "node": "hs_a",
                "symbol": "",
                "_s_r_a": "page",
            },
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://vip.stock.finance.sina.com.cn/mkt/",
            },
            timeout=15,
        )
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list):
            raise RuntimeError("sina snapshot returned malformed data")
        if not items:
            break
        all_items.extend(items)
        if len(items) < page_size:
            break
        page += 1
    if not all_items:
        raise RuntimeError("sina returned empty data")
    df = pd.DataFrame(all_items)
    for col in ("mktcap", "nmc"):
        if col in df.columns:
            # Sina exposes market caps in ten-thousand yuan; normalize to yuan.
            df[col] = pd.to_numeric(df[col], errors="coerce") * 10000
    return _normalize(df, source="sina")


def _fetch_em_datacenter() -> pd.DataFrame:
    """Fetch via eastmoney datacenter xuangu API.

    This works even on weekends (returns last trading day data).
    """
    url = "https://data.eastmoney.com/dataapi/xuangu/list"
    all_items = []
    page = 1
    page_size = 500

    while True:
        params = {
            "st": "SECURITY_CODE",
            "sr": "1",
            "ps": str(page_size),
            "p": str(page),
            "sty": "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,NEW_PRICE,"
                   "CHANGE_RATE,VOLUME_RATIO,DEAL_AMOUNT,TURNOVERRATE,"
                   "PE9,PBNEWMRQ,TOTAL_MARKET_CAP,CIRCULATION_MARKET_CAP",
            "filter": '(MARKET+in+("上交所主板","深交所主板","深交所创业板","上交所科创板","北交所"))',
            "source": "SELECT_SECURITIES",
            "client": "WEB",
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://data.eastmoney.com/xuangu/",
        }

        resp = _eastmoney_get(url, params=params, headers=headers, timeout=30)
        data = resp.json()

        if not data.get("success"):
            raise RuntimeError(f"em_datacenter API error: {data.get('message', 'unknown')}")

        items = data["result"]["data"]
        all_items.extend(items)

        total_count = data["result"]["count"]
        if page * page_size >= total_count:
            break
        page += 1

    if not all_items:
        raise RuntimeError("em_datacenter returned no data")

    df = pd.DataFrame(all_items)
    return _normalize(df, source="em_datacenter")


def _eastmoney_get(url: str, **kwargs) -> requests.Response:
    """GET EastMoney endpoints through one throttled shared session.

    EastMoney endpoints are useful but more sensitive to bursty access than
    lightweight direct sources. Keeping all direct calls behind one retrying
    session, a process-wide interval, and a little jitter follows the same
    anti-ban pattern used by a-stock-data's ``em_get`` helper.
    """
    global _EM_LAST_REQUEST_AT, _EM_SESSION
    with _EM_LOCK:
        if _EM_SESSION is None:
            _EM_SESSION = _build_eastmoney_session()
        elapsed = time.monotonic() - _EM_LAST_REQUEST_AT
        interval = _eastmoney_request_interval_seconds()
        if elapsed < interval:
            time.sleep(interval - elapsed)
        response = _EM_SESSION.get(url, **kwargs)
        _EM_LAST_REQUEST_AT = time.monotonic()
    response.raise_for_status()
    return response


def _build_eastmoney_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=2,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _eastmoney_request_interval_seconds() -> float:
    min_interval = _float_env(
        "SCREENING_EASTMONEY_MIN_INTERVAL_SEC",
        _EM_REQUEST_MIN_INTERVAL_SECONDS,
    )
    jitter = _float_env(
        "SCREENING_EASTMONEY_JITTER_SEC",
        _EM_REQUEST_JITTER_SECONDS,
    )
    return max(min_interval, 0.0) + random.uniform(0.0, max(jitter, 0.0))


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name, "").strip()
    return float(value) if value else float(default)


def _fetch_tushare() -> pd.DataFrame:
    """Fetch latest available A-share snapshot via Tushare Pro.

    Tushare is not a real-time source here. It is used as a resilient fallback
    by joining the latest open trading day's daily quote and daily_basic data.
    """
    token = (
        os.getenv("TUSHARE_TOKEN", "").strip()
        or os.getenv("TUSHARE_API_TOKEN", "").strip()
    )
    if not token:
        raise RuntimeError("tushare requires TUSHARE_TOKEN")

    import tushare as ts

    pro = ts.pro_api(token)
    _configure_tushare_client(pro, token=token)
    trade_date = _resolve_tushare_trade_date(pro)
    daily = pro.daily(
        trade_date=trade_date,
        fields="ts_code,trade_date,close,pct_chg,amount",
    )
    daily_basic = pro.daily_basic(
        trade_date=trade_date,
        fields="ts_code,turnover_rate,volume_ratio,pe,pb,total_mv,circ_mv",
    )
    stock_basic = pro.stock_basic(
        exchange="",
        list_status="L",
        fields="ts_code,symbol,name,industry",
    )

    if daily is None or daily.empty:
        raise RuntimeError(f"tushare daily returned empty data for {trade_date}")
    if daily_basic is None or daily_basic.empty:
        raise RuntimeError(f"tushare daily_basic returned empty data for {trade_date}")

    return _prepare_tushare_snapshot(daily, daily_basic, stock_basic)


def _configure_tushare_client(pro: object, *, token: str) -> None:
    try:
        setattr(pro, "_DataApi__token", token)
    except Exception as exc:
        logger.debug("swallowed exception in %s: %s", "src/services/screening/snapshot.py", type(exc).__name__)
    http_url = (
        os.getenv("TUSHARE_API_URL", "").strip()
        or os.getenv("TUSHARE_HTTP_URL", "").strip()
        or _DEFAULT_TUSHARE_HTTP_URL
    )
    try:
        setattr(pro, "_DataApi__http_url", http_url)
    except Exception as exc:
        logger.debug("swallowed exception in %s: %s", "src/services/screening/snapshot.py", type(exc).__name__)
def _resolve_tushare_trade_date(pro) -> str:
    """Return the latest open trade date for Tushare requests."""
    explicit = os.getenv("TUSHARE_TRADE_DATE", "").strip()
    if explicit:
        return explicit

    end = date.today()
    start = end - timedelta(days=30)
    calendar = pro.trade_cal(
        exchange="",
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        is_open="1",
        fields="cal_date,is_open",
    )
    if calendar is None or calendar.empty or "cal_date" not in calendar.columns:
        raise RuntimeError("tushare trade_cal returned no open trading days")
    return str(calendar["cal_date"].max())


def _fetch_fuyao() -> pd.DataFrame:
    """同花顺（扶摇）全市场实时快照 → 标准快照 schema。

    扶摇 ``/api/a-share/prices/snapshot`` 单次可覆盖全市场（实测 5584 只、
    0.9~1.4s），口径与 DSA 一致：volume 单位股、amount 单位元、
    ``price_change_ratio_pct`` 已是百分数（不除 100）。

    扶摇快照不含 PE/PB/市值/量比/换手率，这些列在此留空，由
    ``fetch_snapshot_with_fallback`` 依据 ``required_columns`` 决定是否继续
    回落到下一数据源（tushare / sina 等）。
    """
    from data_provider.fuyao_client import FuyaoClient
    from src.config import get_config

    cfg = get_config()
    api_key = (getattr(cfg, "fuyao_api_key", None) or "").strip()
    if not api_key:
        raise RuntimeError("fuyao requires FUYAO_API_KEY")
    if not bool(getattr(cfg, "fuyao_enabled", False)):
        raise RuntimeError("fuyao disabled by FUYAO_ENABLED=false")

    client = FuyaoClient(
        api_key=api_key,
        base_url=getattr(cfg, "fuyao_base_url", "https://fuyao.aicubes.cn"),
        timeout=float(getattr(cfg, "fuyao_timeout_seconds", 20.0) or 20.0),
    )
    try:
        rows, total, server_ts = client.snapshot_all()
    finally:
        client.close()

    from data_provider.fuyao_fetcher import _code_name_map

    name_map = _code_name_map()
    records: list[dict[str, object]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ticker") or "").strip()
        if not code:
            code = str(row.get("thscode") or "").split(".")[0]
        if len(code) != 6 or not code.isdigit():
            continue
        price = _to_optional_float(row.get("last_price"))
        if price is None or price <= 0:
            continue
        records.append(
            {
                "code": code,
                "name": str(row.get("name") or name_map.get(code) or ""),
                "price": price,
                "change_pct": _to_optional_float(row.get("price_change_ratio_pct")),
                "amount": _to_optional_float(row.get("turnover")),
                # 扶摇快照自带开盘/最高/最低/昨收/成交量（volume 单位股），
                # 之前只取 price/amount 会让量比、振幅、K 线类策略列缺失。
                "open": _to_optional_float(row.get("open_price") or row.get("open")),
                "high": _to_optional_float(row.get("high_price") or row.get("highest_price")),
                "low": _to_optional_float(row.get("low_price") or row.get("lowest_price")),
                "pre_close": _to_optional_float(
                    row.get("prev_price") or row.get("prev_close_price") or row.get("pre_close")
                ),
                "volume": _to_optional_float(row.get("volume")),
                "total_mv": None,
                "circ_mv": None,
                "pe_ratio": None,
                "pb_ratio": None,
                "volume_ratio": None,
                "turnover_rate": None,
            }
        )

    if not records:
        raise RuntimeError(
            f"fuyao snapshot returned no valid rows (total={total}, server_ts={server_ts})"
        )
    df = pd.DataFrame(records)
    logger.info(
        "[fuyao snapshot] %d rows ingested (upstream total=%s, server_ts=%s)",
        len(df),
        total,
        server_ts,
    )
    out = _normalize(df, source="fuyao")
    out.attrs["fuyao_snapshot_at"] = server_ts
    return out


def _to_optional_float(value: object) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


_VALUATION_MERGE_MAX_AGE_HOURS = 24.0
# 同一份 last-good 缓存会被反复读取（每次选股），按 (path, mtime) 缓存解析结果，
# 避免每次都给 1MB+ JSON 反序列化。
_VALUATION_CACHE_MEMO: dict[str, tuple[float, pd.DataFrame]] = {}
_VALUATION_CACHE_MEMO_LOCK = threading.Lock()


def _load_cached_snapshot_frame(path: Path) -> pd.DataFrame | None:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    with _VALUATION_CACHE_MEMO_LOCK:
        memo = _VALUATION_CACHE_MEMO.get(key)
        if memo is not None and memo[0] == mtime:
            return memo[1]
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("version") != _SNAPSHOT_CACHE_VERSION:
        return None
    frame = payload.get("frame") or {}
    columns = frame.get("columns") or []
    data = frame.get("data") or []
    if "code" not in columns:
        return None
    cached = pd.DataFrame(data, columns=columns)
    with _VALUATION_CACHE_MEMO_LOCK:
        _VALUATION_CACHE_MEMO[key] = (mtime, cached)
    return cached


def _merge_valuation_from_cache(
    df: pd.DataFrame,
    path_like: str | Path | None,
    missing_columns: list[str],
) -> pd.DataFrame:
    """用 last-good 快照缓存里的估值列补齐 ``df``，补不上就原样返回。

    只补数值型的估值/流动性列（PE、PB、总市值、流通市值、量比、换手率），
    以 ``code`` 为键左连接；缓存超过 24h 或读取失败时不做任何修改。
    """
    if path_like is None or not missing_columns:
        return df
    path = Path(path_like)
    try:
        stat = path.stat()
        if (time.time() - stat.st_mtime) / 3600.0 > _VALUATION_MERGE_MAX_AGE_HOURS:
            logger.info("Valuation merge skipped: cache older than 24h (%s)", path)
            return df
        cached = _load_cached_snapshot_frame(path)
        if cached is None:
            return df
    except Exception as exc:  # noqa: BLE001 - 补列失败不应影响主流程
        logger.info("Valuation merge skipped: cannot read cache (%s): %s", path, exc)
        return df

    merge_cols = [c for c in missing_columns if c in cached.columns]
    if not merge_cols:
        return df

    left = df.copy()
    right = cached[["code"] + merge_cols].copy()
    left["code"] = left["code"].astype(str).str.strip()
    right["code"] = right["code"].astype(str).str.strip().str.zfill(6)
    right = right.drop_duplicates(subset=["code"])
    merged = left.merge(right, on="code", how="left", suffixes=("", "_cache"))
    for col in merge_cols:
        cache_col = f"{col}_cache"
        if cache_col in merged.columns:
            merged[col] = pd.to_numeric(merged[cache_col], errors="coerce")
            merged.drop(columns=[cache_col], inplace=True)
    filled = merged[merge_cols].notna().any(axis=1).sum() if merge_cols else 0
    if filled == 0:
        logger.info("Valuation merge produced no values; keep original snapshot")
        return df
    merged.attrs.update(df.attrs)
    merged.attrs["valuation_merged_columns"] = merge_cols
    merged.attrs["valuation_cache"] = str(path)
    logger.info(
        "Valuation columns %s merged from last-good cache: %d/%d rows have values",
        merge_cols,
        int(filled),
        len(merged),
    )
    return merged


def _prepare_tushare_snapshot(
    daily: pd.DataFrame,
    daily_basic: pd.DataFrame,
    stock_basic: pd.DataFrame | None,
) -> pd.DataFrame:
    """Join and unit-normalize Tushare tables into the common snapshot schema."""
    merged = daily.merge(daily_basic, on="ts_code", how="left")
    if stock_basic is not None and not stock_basic.empty:
        merged = merged.merge(stock_basic, on="ts_code", how="left")
    if "symbol" not in merged.columns:
        merged["symbol"] = merged["ts_code"].astype(str).str.split(".").str[0]
    else:
        fallback_symbol = merged["ts_code"].astype(str).str.split(".").str[0]
        merged["symbol"] = merged["symbol"].fillna(fallback_symbol)

    # Tushare units: amount is thousand yuan; market caps are ten-thousand yuan.
    for col, multiplier in {
        "amount": 1000,
        "total_mv": 10000,
        "circ_mv": 10000,
    }.items():
        if col in merged.columns:
            merged[col] = pd.to_numeric(merged[col], errors="coerce") * multiplier

    return _normalize(merged, source="tushare")


def _normalize(df: pd.DataFrame, source: str) -> pd.DataFrame:
    """Normalize column names to a standard schema.

    Standard columns: code, name, price, change_pct, amount, total_mv,
                      circ_mv, pe_ratio, pb_ratio, volume_ratio, turnover_rate
    """
    df = df.copy()

    if source == "efinance":
        standard_cols = {
            "code": ["股票代码", "代码"],
            "name": ["股票名称", "名称"],
            "price": ["最新价"],
            "change_pct": ["涨跌幅"],
            "amount": ["成交额"],
            "total_mv": ["总市值"],
            "circ_mv": ["流通市值"],
            "pe_ratio": ["动态市盈率", "市盈率(动)"],
            "pb_ratio": ["市净率"],
            "volume_ratio": ["量比"],
            "turnover_rate": ["换手率"],
            "industry": ["行业", "所属行业", "行业板块"],
            "concepts": ["概念", "概念题材", "题材"],
        }
    elif source == "akshare_em":
        standard_cols = {
            "code": ["代码"],
            "name": ["名称"],
            "price": ["最新价"],
            "change_pct": ["涨跌幅"],
            "amount": ["成交额"],
            "total_mv": ["总市值"],
            "circ_mv": ["流通市值"],
            "pe_ratio": ["市盈率-动态", "市盈率(动)"],
            "pb_ratio": ["市净率"],
            "volume_ratio": ["量比"],
            "turnover_rate": ["换手率"],
            "industry": ["行业", "所属行业", "行业板块"],
            "concepts": ["概念", "概念题材", "题材"],
        }
    elif source == "sina":
        standard_cols = {
            "code": ["code"],
            "name": ["name"],
            "price": ["trade"],
            "change_pct": ["changepercent"],
            "amount": ["amount"],
            "total_mv": ["mktcap"],
            "circ_mv": ["nmc"],
            "pe_ratio": ["per"],
            "pb_ratio": ["pb"],
            "turnover_rate": ["turnoverratio"],
        }
    elif source == "em_datacenter":
        standard_cols = {
            "code": ["SECURITY_CODE"],
            "name": ["SECURITY_NAME_ABBR"],
            "price": ["NEW_PRICE"],
            "change_pct": ["CHANGE_RATE"],
            "amount": ["DEAL_AMOUNT"],
            "total_mv": ["TOTAL_MARKET_CAP"],
            "circ_mv": ["CIRCULATION_MARKET_CAP"],
            "pe_ratio": ["PE9"],
            "pb_ratio": ["PBNEWMRQ"],
            "volume_ratio": ["VOLUME_RATIO"],
            "turnover_rate": ["TURNOVERRATE"],
            "industry": ["INDUSTRY", "INDUSTRY_NAME", "BOARD_NAME"],
            "concepts": ["CONCEPT", "CONCEPT_NAME", "THEME_NAME"],
        }
    elif source == "tushare":
        standard_cols = {
            "code": ["symbol", "code"],
            "name": ["name"],
            "price": ["close"],
            "change_pct": ["pct_chg"],
            "amount": ["amount"],
            "total_mv": ["total_mv"],
            "circ_mv": ["circ_mv"],
            "pe_ratio": ["pe"],
            "pb_ratio": ["pb"],
            "volume_ratio": ["volume_ratio"],
            "turnover_rate": ["turnover_rate"],
            "industry": ["industry"],
            "concepts": ["concepts"],
        }
    elif source == "fuyao":
        # 已在 _fetch_fuyao 内构建标准列，这里做兜底映射，防止上游字段名变化
        standard_cols = {
            "code": ["code", "ticker"],
            "name": ["name"],
            "price": ["price", "last_price"],
            "change_pct": ["change_pct", "price_change_ratio_pct"],
            "amount": ["amount", "turnover"],
            "open": ["open", "open_price"],
            "high": ["high", "high_price", "highest_price"],
            "low": ["low", "low_price", "lowest_price"],
            "pre_close": ["pre_close", "prev_price", "prev_close_price"],
            "volume": ["volume"],
            "total_mv": ["total_mv"],
            "circ_mv": ["circ_mv"],
            "pe_ratio": ["pe_ratio"],
            "pb_ratio": ["pb_ratio"],
            "volume_ratio": ["volume_ratio"],
            "turnover_rate": ["turnover_rate"],
        }
    else:
        standard_cols = {}

    df = _rename_standard_columns(df, standard_cols)

    # Coerce numeric columns
    numeric_cols = [
        "price", "change_pct", "amount", "total_mv", "circ_mv",
        "pe_ratio", "pb_ratio", "volume_ratio", "turnover_rate",
        "open", "high", "low", "pre_close", "volume",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # Drop rows without a valid price
    if "price" in df.columns:
        df = df.dropna(subset=["price"])
        df = df[df["price"] > 0]

    df.attrs["snapshot_source"] = source
    return df


def _rename_standard_columns(
    df: pd.DataFrame,
    standard_cols: dict[str, list[str]],
) -> pd.DataFrame:
    """Rename the first matching source column for each standard field."""
    rename_map: dict[str, str] = {}
    for standard_name, candidates in standard_cols.items():
        for candidate in candidates:
            if candidate in df.columns:
                rename_map[candidate] = standard_name
                break
    return df.rename(columns=rename_map)
