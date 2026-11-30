# -*- coding: utf-8 -*-
"""Data capability and quality endpoints."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.deps import get_config_dep, get_database_manager
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.data_capability import DataCapabilityOverviewResponse
from src.config import Config
from src.services.data_capability_service import DataCapabilityService
from src.services.cross_source_validation_service import CrossSourceValidationService
from src.services.data_source_health_service import DataSourceHealthService
from src.services.dividend_event_service import DividendEventService
from src.services.market_light_snapshot_service import MarketLightSnapshotService
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

router = APIRouter()


def _overview_response(config: Config, *, runtime_scheduler: object = None) -> DataCapabilityOverviewResponse:
    try:
        payload = DataCapabilityService(
            config=config,
            runtime_scheduler=runtime_scheduler,
        ).get_overview()
        return DataCapabilityOverviewResponse.model_validate(payload)
    except Exception as exc:  # noqa: BLE001 - keep diagnostics fail-open at API boundary.
        logger.error("Failed to build data capability overview: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": "Failed to build data capability overview",
            },
        )


@router.get(
    "/overview",
    response_model=DataCapabilityOverviewResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Get data capability overview",
    description="Return provider capabilities, dataset quality, and source priority without exposing secrets.",
)
def get_data_overview(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> DataCapabilityOverviewResponse:
    """Return the canonical read-only data overview."""
    return _overview_response(
        config,
        runtime_scheduler=getattr(request.app.state, "runtime_scheduler_service", None),
    )


@router.get(
    "/capabilities",
    response_model=DataCapabilityOverviewResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Get data provider capabilities",
    description="Alias of /data/overview for clients that only need capability metadata.",
)
def get_data_capabilities(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> DataCapabilityOverviewResponse:
    """Return the data overview under the capability-oriented alias."""
    return _overview_response(
        config,
        runtime_scheduler=getattr(request.app.state, "runtime_scheduler_service", None),
    )


@router.get(
    "/daily-integrity",
    summary="Read-only daily-bar price-adjustment integrity report",
    description=(
        "B3: return adjustment counts, NULL rows, mixed-adjustment codes, "
        "index presence and a coarse recent-bar gap check. Never writes."
    ),
)
def get_daily_integrity(
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    """Same payload that is logged at boot after the self-healing migration."""
    return db_manager.get_stock_daily_integrity_report()


@router.get(
    "/source-health",
    summary="Read-only persisted provider health",
    description=(
        "P0: return recent provider attempts and per-provider success/latency summary. "
        "Observational only; never used as an analysis input."
    ),
)
def get_source_health(
    provider: Optional[str] = None,
    data_type: Optional[str] = None,
    limit: int = 100,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    service = DataSourceHealthService(db_manager)
    return {
        "summary": service.summary(),
        "items": service.recent(provider=provider, data_type=data_type, limit=limit),
    }


class DividendSyncRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=16)


@router.get(
    "/dividend-events",
    summary="Read-only dividend candidate events",
    description=(
        "P1: return Tushare dividend candidates with provenance. "
        "These facts are never applied to P&L or fills."
    ),
)
def get_dividend_events(
    code: Optional[str] = None,
    limit: int = 100,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    items = DividendEventService(db_manager).list_events(code=code, limit=limit)
    return {"count": len(items), "items": items}


@router.post(
    "/dividend-events/sync",
    summary="Explicitly sync dividend candidates for one code",
    description="Fetch from Tushare on demand. No automatic P&L application.",
)
def sync_dividend_events(
    payload: DividendSyncRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    touched = DividendEventService(db_manager).sync(payload.code.strip())
    return {"code": payload.code.strip(), "touched": touched}


class MarketLightSyncRequest(BaseModel):
    region: str = Field("cn", min_length=2, max_length=8)


@router.get(
    "/market-light-snapshots",
    summary="Read-only persisted market light snapshots",
    description=(
        "P2: return deterministic market-light fact snapshots. "
        "These rows are evidence only and never enter scoring or screening."
    ),
)
def get_market_light_snapshots(
    region: Optional[str] = None,
    trade_date: Optional[str] = None,
    limit: int = 100,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    service = MarketLightSnapshotService(db_manager)
    if trade_date:
        snapshot = service.get(region or "cn", trade_date)
        return {"count": 1 if snapshot else 0, "items": [snapshot] if snapshot else []}
    items = service.list_snapshots(region=region, limit=limit)
    return {"count": len(items), "items": items}


@router.post(
    "/market-light-snapshots/sync",
    summary="Build and persist one current market light snapshot",
    description="P2: deterministic snapshot only; no LLM call and no scoring input.",
)
def sync_market_light_snapshot(
    payload: MarketLightSyncRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    try:
        return MarketLightSnapshotService(db_manager).sync_current(payload.region)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - keep API error shape explicit
        logger.error("Failed to sync market light snapshot: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": "Failed to sync market light snapshot",
            },
        ) from exc


class CrossSourceCheckRequest(BaseModel):
    code: str = Field(..., description="六位 A 股代码，如 600519")
    dates: Optional[List[str]] = Field(
        default=None, description="指定交易日 YYYY-MM-DD；不传则取最近 limit 根 bar"
    )
    limit: int = Field(default=5, ge=1, le=60)
    probe_key: bool = Field(
        default=False, description="是否先实探扶摇 Key（会产生一次网络请求）"
    )


@router.get(
    "/fuyao/status",
    summary="扶摇同花顺数据源配置与口径状态",
    description=(
        "不返回任何密钥值。默认不发起网络请求；probe=true 才实探一次 Key。"
        "扶摇日线锁定 adjust=none，与 DSA 单一不复权口径同口径。"
    ),
)
def get_fuyao_status(
    probe: bool = False,
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    service = CrossSourceValidationService(config=config)
    payload = service.status()
    if probe:
        payload["probe"] = service.probe()
    return payload


@router.get(
    "/cross-source-checks",
    summary="List same-basis cross-source close-price checks",
    description=(
        "P2 evidence records only. Divergences fail closed: no price is rewritten, "
        "and no scoring, screening or fill path reads this table."
    ),
)
def list_cross_source_checks(
    code: Optional[str] = None,
    limit: int = 100,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    items = CrossSourceValidationService(db_manager).list_checks(
        code=code, limit=limit
    )
    return {"count": len(items), "items": items}


@router.post(
    "/cross-source-checks/run",
    summary="Run a same-basis cross-source sample check",
    description=(
        "Compares only stock_daily bars with price_adjustment=none against "
        "fuyao raw (adjust=none) closes. Mixed/unknown local adjustments are "
        "skipped rather than normalised. Missing key returns unavailable."
    ),
)
def run_cross_source_check(
    payload: CrossSourceCheckRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    try:
        return CrossSourceValidationService(db_manager, config).run(
            payload.code,
            dates=payload.dates,
            limit=payload.limit,
            probe_key=payload.probe_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - keep API error shape explicit
        logger.error("Failed to run cross-source check: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": "Failed to run cross-source check",
            },
        ) from exc
