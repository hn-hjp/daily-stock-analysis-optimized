# -*- coding: utf-8 -*-
"""
===================================
API · 市场看板
===================================

移植自 tick-stock-panel 的 ``/api/overview/market`` 接口族，落到 DSA 的
``/api/v1/dashboard`` 命名空间：

  * ``GET  /overview``            看板聚合载荷（指数/广度/分布/涨停梯队/榜单/热度/情绪）
  * ``GET  /history``             本地日线档案覆盖度与预热进度
  * ``POST /history/warmup``      触发全市场 60 日日线预热（后台线程）
  * ``GET  /emotion/config``      情绪评分口径（维度/权重/区间）
  * ``PUT  /emotion/config``      保存情绪评分口径
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Query

from api.v1.errors import api_error
from api.v1.schemas.common import ErrorResponse
from src.services import dashboard_history as history
from src.services import dashboard_service as dashboard
from src.services import realtime_monitor_service as monitor

router = APIRouter(responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})
logger = logging.getLogger(__name__)


@router.get("/overview", summary="市场看板聚合数据")
def get_overview(refresh: bool = Query(False, description="true 时跳过 60s 缓存强制重算")) -> dict:
    try:
        return dashboard.build_overview(refresh=refresh)
    except RuntimeError as exc:
        raise api_error(503, "dashboard_unavailable", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("[dashboard] 看板构建失败")
        raise api_error(503, "dashboard_unavailable", f"看板数据构建失败: {exc}") from exc


@router.get("/history", summary="本地日线档案状态")
def get_history_status() -> dict:
    return history.status()


@router.post("/history/warmup", summary="预热全市场日线档案")
def post_history_warmup(
    force: bool = Query(False, description="true 时重拉全部标的（默认只补缺失）"),
) -> dict:
    try:
        return history.start_warmup(force=force, trigger="api")
    except Exception as exc:  # noqa: BLE001
        logger.exception("[dashboard] 日线预热启动失败")
        raise api_error(503, "warmup_unavailable", f"日线预热启动失败: {exc}") from exc


@router.get("/emotion/config", summary="情绪评分口径")
def get_emotion_config() -> dict:
    return dashboard.emotion_public_config()


@router.put("/emotion/config", summary="保存情绪评分口径")
def put_emotion_config(config: dict = Body(default_factory=dict)) -> dict:
    try:
        return dashboard.save_emotion_config(config)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[dashboard] 保存情绪口径失败")
        raise api_error(422, "invalid_config", f"保存失败: {exc}") from exc


# ---------------------------------------------------------------- 实时监控（同花顺扶摇）

@router.get("/monitor/status", summary="同花顺行情实时监控状态")
def get_monitor_status() -> dict:
    return monitor.monitor_status()


@router.post("/monitor/start", summary="开启同花顺行情实时监控")
def post_monitor_start(
    interval: float | None = Query(None, ge=2, le=60, description="轮询间隔（秒），默认 5"),
) -> dict:
    try:
        return monitor.start_monitor(interval=interval)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[dashboard] 实时监控启动失败")
        raise api_error(503, "monitor_unavailable", f"实时监控启动失败: {exc}") from exc


@router.post("/monitor/stop", summary="停止同花顺行情实时监控")
def post_monitor_stop() -> dict:
    return monitor.stop_monitor()


@router.get("/monitor/movers", summary="监控快照里的涨幅/跌幅/涨速榜")
def get_monitor_movers(limit: int = Query(20, ge=1, le=60)) -> dict:
    service = monitor.get_monitor()
    return {"movers": service.movers(limit=limit), "status": service.status()}


@router.get("/monitor/quotes", summary="按代码取监控快照（缺失时实时补取）")
def get_monitor_quotes(codes: str = Query(..., description="逗号分隔的 6 位代码，最多 200 个")) -> dict:
    code_list = [code.strip() for code in codes.split(",") if code.strip()][:200]
    if not code_list:
        raise api_error(422, "invalid_codes", "codes 不能为空")
    try:
        quotes = monitor.get_monitor().quotes_for(code_list)
    except Exception as exc:  # noqa: BLE001
        raise api_error(503, "quote_unavailable", f"取实时报价失败: {exc}") from exc

    # 扶摇快照不覆盖 ETF 等品种时，用统一行情兜底，避免批量接口静默缺项
    missing = [code for code in code_list if code not in quotes]
    fallback: dict[str, dict] = {}
    if missing:
        try:
            from src.services.stock_service import StockService

            service = StockService()
            for code in missing:
                data = service.get_realtime_quote(code)
                if data:
                    fallback[code] = data
        except Exception as exc:  # noqa: BLE001
            logger.warning("[dashboard] 批量报价兜底失败: %s", exc)

    payload: dict[str, dict] = {}
    for code in code_list:
        quote = quotes.get(code)
        if quote is not None:
            payload[code] = {
                "code": quote.code,
                "name": quote.name,
                "price": quote.price,
                "change_pct": quote.change_pct,
                "change_amount": quote.change_amount,
                "open": quote.open_price,
                "high": quote.high,
                "low": quote.low,
                "pre_close": quote.pre_close,
                "volume": quote.volume,
                "amount": quote.amount,
                "provider_timestamp": quote.provider_timestamp,
            }
            continue
        data = fallback.get(code)
        if data is not None:
            payload[code] = {
                "code": data.get("stock_code", code),
                "name": data.get("stock_name"),
                "price": data.get("current_price"),
                "change_pct": data.get("change_percent"),
                "change_amount": data.get("change"),
                "open": data.get("open"),
                "high": data.get("high"),
                "low": data.get("low"),
                "pre_close": data.get("prev_close"),
                "volume": data.get("volume"),
                "amount": data.get("amount"),
                "provider_timestamp": data.get("update_time"),
            }

    return {
        "as_of": dashboard_now_iso(),
        "source": "同花顺扶摇",
        "quotes": payload,
    }


def dashboard_now_iso() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")
