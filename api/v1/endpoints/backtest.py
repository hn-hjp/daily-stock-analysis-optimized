# -*- coding: utf-8 -*-
"""Backtest endpoints."""

from __future__ import annotations

import logging
import os
from datetime import date
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.deps import get_database_manager
from api.v1.schemas.backtest import (
    BacktestEvidenceResponse,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestResultItem,
    BacktestResultsResponse,
    PerformanceMetrics,
)
from api.v1.schemas.common import ErrorResponse
from src.core.portfolio_backtest import BacktestConfig, PortfolioBar, PortfolioBacktestEngine
from src.core.portfolio_walkforward import (
    PRIMARY_OBJECTIVES,
    run_walkforward,
)
from src.services.backtest_evidence_service import BacktestEvidenceService
from src.services.backtest_service import BacktestService
from src.services.portfolio_backtest_service import (
    COST_PROFILES,
    STRATEGIES,
    STRATEGY_SPECS,
    PortfolioBacktestService,
)
from src.services.portfolio_guardian_service import PortfolioGuardianService
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

router = APIRouter()

PORTFOLIO_BACKTEST_ENV = "PORTFOLIO_BACKTEST_ENABLED"
BacktestAnalysisPhaseQuery = Literal["premarket", "intraday", "postmarket", "unknown"]


class PortfolioBarPayload(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    prev_close: Optional[float] = None
    price_adjustment: Optional[str] = "none"
    source_batch_id: Optional[str] = None


class PortfolioBacktestRequest(BaseModel):
    code: str = ""
    market: str = "cn"
    bars: List[PortfolioBarPayload] = Field(default_factory=list)
    signals: Dict[str, str] = Field(default_factory=dict)
    config: Dict[str, Any] = Field(default_factory=dict)


class PortfolioBacktestFromDbRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=16)
    start_date: date
    end_date: date
    strategy: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)


class PortfolioWalkForwardRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=16)
    start_date: date
    end_date: date
    strategy: Optional[str] = None
    train_days: Optional[int] = Field(None, ge=1, le=2000)
    test_days: Optional[int] = Field(None, ge=1, le=1000)
    step_days: Optional[int] = Field(None, ge=1, le=1000)
    param_grid: Dict[str, List[Any]] = Field(default_factory=dict)
    config: Dict[str, Any] = Field(default_factory=dict)
    objective: Optional[str] = None
    direction: Optional[str] = None
    min_trades_oos: Optional[int] = Field(None, ge=0, le=10000)


class PortfolioGuardianRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=16)
    start_date: date
    end_date: date
    strategy: str = "buy_and_hold"
    config: Dict[str, Any] = Field(default_factory=dict)


def _require_portfolio_backtest_enabled() -> None:
    value = (os.getenv(PORTFOLIO_BACKTEST_ENV) or "true").strip().lower()
    if value in {"0", "false", "off", "no"}:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "feature_disabled",
                "message": "可执行策略回测已关闭，设置 PORTFOLIO_BACKTEST_ENABLED=true 可启用",
            },
        )


def _validate_analysis_date_range(
    analysis_date_from: Optional[date],
    analysis_date_to: Optional[date],
) -> None:
    if analysis_date_from and analysis_date_to and analysis_date_from > analysis_date_to:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_params",
                "message": "analysis_date_from cannot be after analysis_date_to",
            },
        )


@router.post(
    "/run",
    response_model=BacktestRunResponse,
    responses={
        200: {"description": "回测执行完成"},
        400: {"description": "请求参数错误", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="触发回测",
    description="对历史分析记录进行回测评估，并写入 backtest_results/backtest_summaries",
)
def run_backtest(
    request: BacktestRunRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> BacktestRunResponse:
    try:
        _validate_analysis_date_range(request.analysis_date_from, request.analysis_date_to)
        service = BacktestService(db_manager)
        stats = service.run_backtest(
            code=request.code,
            force=request.force,
            eval_window_days=request.eval_window_days,
            min_age_days=request.min_age_days,
            analysis_date_from=request.analysis_date_from,
            analysis_date_to=request.analysis_date_to,
            limit=request.limit,
        )
        return BacktestRunResponse(**stats)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_params", "message": str(exc)},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Backtest execution failed: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"回测执行失败: {str(exc)}"},
        )


@router.get(
    "/runs/{run_id}/evidence",
    response_model=BacktestEvidenceResponse,
    responses={
        404: {"description": "该 run 没有证据（旧结果或证据表尚未创建）"},
    },
    summary="查询某轮回测的可复现证据",
    description=(
        "A2: return the data/config/code/runtime SHA-256 fingerprints, "
        "the combined reproducibility hash, the bar snapshot range and "
        "three explicit limitations. Read-only."
    ),
)
def get_backtest_evidence(
    run_id: str,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> BacktestEvidenceResponse:
    payload = BacktestEvidenceService(db_manager).get(run_id)
    if payload is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "not_found",
                "message": f"未找到回测证据 {run_id}（旧结果或证据表尚未创建）",
            },
        )
    return BacktestEvidenceResponse(**payload)


@router.post(
    "/portfolio/run",
    summary="可执行策略回测（自携日线，只读）",
    description=(
        "B1 independent engine: T+1, limit-up/down refusal, whole lots, "
        "fees, FIFO cost, raw-price fills, CAGR/Sharpe/max drawdown. "
        "Never writes to the database."
    ),
)
def run_portfolio_backtest(payload: PortfolioBacktestRequest) -> Dict[str, Any]:
    _require_portfolio_backtest_enabled()
    bars = [
        PortfolioBar(
            date=bar.date,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            prev_close=bar.prev_close,
            price_adjustment=bar.price_adjustment,
            source_batch_id=bar.source_batch_id,
        )
        for bar in payload.bars
    ]
    engine = PortfolioBacktestEngine(BacktestConfig.from_dict(payload.config))
    return engine.run(
        bars=bars,
        signals=payload.signals,
        code=payload.code,
        market=payload.market,
    )


@router.get(
    "/portfolio/strategies",
    summary="回测策略与参数元数据",
    description="Built-in strategies, parameter bounds, cost profiles and tuned walk-forward defaults.",
)
def list_portfolio_strategies() -> Dict[str, Any]:
    from src.config import get_config

    cfg = get_config()
    defaults = PortfolioBacktestService.default_settings()
    return {
        "default_strategy": defaults["strategy"],
        "strategies": [
            {"id": strategy_id, **spec}
            for strategy_id, spec in STRATEGY_SPECS.items()
        ],
        "cost_profiles": [
            {"id": profile_id, **rates}
            for profile_id, rates in COST_PROFILES.items()
        ],
        "objectives": [
            {"id": objective, "direction": direction}
            for objective, direction in PRIMARY_OBJECTIVES.items()
        ],
        "walkforward_defaults": {
            "train_days": int(getattr(cfg, "portfolio_backtest_wf_train_days", 252)),
            "test_days": int(getattr(cfg, "portfolio_backtest_wf_test_days", 126)),
            "step_days": int(getattr(cfg, "portfolio_backtest_wf_step_days", 126)),
            "min_trades_oos": int(getattr(cfg, "portfolio_backtest_wf_min_trades_oos", 1)),
            "objective": str(getattr(cfg, "portfolio_backtest_wf_objective", "calmar_ratio")),
        },
        "defaults": defaults,
        "limitations": [
            "结果是参数敏感性评估，不是收益承诺；单一标的回测不能代表组合表现。",
            "止损/止盈按收盘触发、次日开盘成交，无法消除跳空缺口。",
        ],
    }


@router.post(
    "/portfolio/run-from-db",
    summary="可执行策略回测（读取本地 stock_daily，只读）",
    description=(
        "B1: build bars from the local single-adjustment daily table and run "
        "a built-in strategy. Read-only; no portfolio/backtest ledger writes."
    ),
)
def run_portfolio_backtest_from_db(
    payload: PortfolioBacktestFromDbRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    _require_portfolio_backtest_enabled()
    service = PortfolioBacktestService(db_manager)
    strategy = payload.strategy or service.default_settings()["strategy"]
    try:
        return service.run_from_db(
            code=payload.code,
            start_date=payload.start_date,
            end_date=payload.end_date,
            strategy=strategy,
            config=payload.config,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_params",
                "message": f"{exc}；可用策略: {', '.join(STRATEGIES)}",
            },
        ) from exc
    except Exception as exc:  # noqa: BLE001 - surface a clean API error
        logger.error("Portfolio backtest failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"可执行策略回测失败: {exc}"},
        ) from exc


@router.post(
    "/portfolio/walk-forward",
    summary="可执行策略滚动样本外验证（只读）",
    description=(
        "B1 follow-up: rolling IS/OOS folds. OOS starts the day after IS ends; "
        "invalid folds are skipped, never counted as zero returns."
    ),
)
def run_portfolio_walk_forward(
    payload: PortfolioWalkForwardRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    _require_portfolio_backtest_enabled()
    from src.config import get_config

    cfg = get_config()
    service = PortfolioBacktestService(db_manager)
    strategy = payload.strategy or service.default_settings()["strategy"]
    train_days = payload.train_days or int(
        getattr(cfg, "portfolio_backtest_wf_train_days", 252)
    )
    test_days = payload.test_days or int(
        getattr(cfg, "portfolio_backtest_wf_test_days", 126)
    )
    step_days = payload.step_days or int(
        getattr(cfg, "portfolio_backtest_wf_step_days", 126)
    )
    objective = payload.objective or str(
        getattr(cfg, "portfolio_backtest_wf_objective", "calmar_ratio")
    )
    min_trades_oos = (
        payload.min_trades_oos
        if payload.min_trades_oos is not None
        else int(getattr(cfg, "portfolio_backtest_wf_min_trades_oos", 1))
    )
    try:
        return run_walkforward(
            service,
            code=payload.code,
            start_date=payload.start_date,
            end_date=payload.end_date,
            strategy=strategy,
            train_days=train_days,
            test_days=test_days,
            step_days=step_days,
            param_grid=payload.param_grid,
            base_config=payload.config,
            objective=objective,
            direction=payload.direction,
            min_trades_oos=min_trades_oos,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_params", "message": str(exc)},
        ) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("Portfolio walk-forward failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"滚动样本外验证失败: {exc}"},
        ) from exc


def _guardian_current_run(
    payload: PortfolioGuardianRequest,
    db_manager: DatabaseManager,
) -> Dict[str, Any]:
    current = PortfolioBacktestService(db_manager).run_from_db(
        code=payload.code,
        start_date=payload.start_date,
        end_date=payload.end_date,
        strategy=payload.strategy,
        config=payload.config,
    )
    if not current.get("able") or not current.get("summary"):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "guardian_unavailable",
                "message": f"当前区间无法出结论：{current.get('unable_reason') or 'no summary'}",
            },
        )
    return current


@router.post(
    "/portfolio/guardian/publish",
    summary="发布守护基线（只读回测 + 基线快照）",
)
def publish_portfolio_guardian(
    payload: PortfolioGuardianRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    _require_portfolio_backtest_enabled()
    current = _guardian_current_run(payload, db_manager)
    data_sha256 = BacktestEvidenceService(db_manager).compute_data_fingerprint()[
        "data_sha256"
    ]
    result = PortfolioGuardianService(db_manager).publish(
        code=payload.code,
        strategy=payload.strategy,
        params=dict(payload.config),
        metrics=dict(current["summary"]),
        data_sha256=data_sha256,
        baseline_bar_count=len(current.get("equity_curve") or []),
    )
    result["summary"] = current["summary"]
    return result


@router.post(
    "/portfolio/guardian/verify",
    summary="守护复验（只读，结果不反馈进取参加权）",
)
def verify_portfolio_guardian(
    payload: PortfolioGuardianRequest,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    _require_portfolio_backtest_enabled()
    current = _guardian_current_run(payload, db_manager)
    data_sha256 = BacktestEvidenceService(db_manager).compute_data_fingerprint()[
        "data_sha256"
    ]
    return PortfolioGuardianService(db_manager).verify(
        code=payload.code,
        strategy=payload.strategy,
        current_metrics=dict(current["summary"]),
        current_data_sha256=data_sha256,
    )


@router.get(
    "/results",
    response_model=BacktestResultsResponse,
    responses={
        200: {"description": "回测结果列表"},
        400: {"description": "请求参数错误", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="获取回测结果",
    description="分页获取回测结果，支持按股票代码过滤",
)
def get_backtest_results(
    code: Optional[str] = Query(None, description="股票代码筛选"),
    eval_window_days: Optional[int] = Query(None, ge=1, le=120, description="评估窗口过滤"),
    analysis_date_from: Optional[date] = Query(None, description="分析日期起始（含）"),
    analysis_date_to: Optional[date] = Query(None, description="分析日期结束（含）"),
    analysis_phase: Optional[BacktestAnalysisPhaseQuery] = Query(None, description="分析阶段过滤：premarket/intraday/postmarket/unknown"),
    page: int = Query(1, ge=1, description="页码"),
    limit: int = Query(20, ge=1, le=200, description="每页数量"),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> BacktestResultsResponse:
    try:
        _validate_analysis_date_range(analysis_date_from, analysis_date_to)
        service = BacktestService(db_manager)
        data = service.get_recent_evaluations(
            code=code,
            eval_window_days=eval_window_days,
            limit=limit,
            page=page,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
            analysis_phase=analysis_phase,
        )
        items = [BacktestResultItem(**item) for item in data.get("items", [])]
        return BacktestResultsResponse(
            total=int(data.get("total", 0)),
            page=page,
            limit=limit,
            items=items,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_params", "message": str(exc)},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Failed to query backtest results: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"查询回测结果失败: {str(exc)}"},
        )


@router.get(
    "/performance",
    response_model=PerformanceMetrics,
    responses={
        200: {"description": "整体回测表现"},
        400: {"description": "请求参数错误", "model": ErrorResponse},
        404: {"description": "无回测汇总", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="获取整体回测表现",
)
def get_overall_performance(
    eval_window_days: Optional[int] = Query(None, ge=1, le=120, description="评估窗口过滤"),
    analysis_date_from: Optional[date] = Query(None, description="分析日期起始（含）"),
    analysis_date_to: Optional[date] = Query(None, description="分析日期结束（含）"),
    analysis_phase: Optional[BacktestAnalysisPhaseQuery] = Query(None, description="分析阶段过滤：premarket/intraday/postmarket/unknown"),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> PerformanceMetrics:
    try:
        _validate_analysis_date_range(analysis_date_from, analysis_date_to)
        service = BacktestService(db_manager)
        summary = service.get_summary(
            scope="overall",
            code=None,
            eval_window_days=eval_window_days,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
            analysis_phase=analysis_phase,
        )
        if summary is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": "未找到整体回测汇总"},
            )
        return PerformanceMetrics(**summary)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_params", "message": str(exc)},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Failed to query overall performance: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"查询整体表现失败: {str(exc)}"},
        )


@router.get(
    "/performance/{code}",
    response_model=PerformanceMetrics,
    responses={
        200: {"description": "单股回测表现"},
        400: {"description": "请求参数错误", "model": ErrorResponse},
        404: {"description": "无回测汇总", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="获取单股回测表现",
)
def get_stock_performance(
    code: str,
    eval_window_days: Optional[int] = Query(None, ge=1, le=120, description="评估窗口过滤"),
    analysis_date_from: Optional[date] = Query(None, description="分析日期起始（含）"),
    analysis_date_to: Optional[date] = Query(None, description="分析日期结束（含）"),
    analysis_phase: Optional[BacktestAnalysisPhaseQuery] = Query(None, description="分析阶段过滤：premarket/intraday/postmarket/unknown"),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> PerformanceMetrics:
    try:
        _validate_analysis_date_range(analysis_date_from, analysis_date_to)
        service = BacktestService(db_manager)
        summary = service.get_summary(
            scope="stock",
            code=code,
            eval_window_days=eval_window_days,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
            analysis_phase=analysis_phase,
        )
        if summary is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"未找到 {code} 的回测汇总"},
            )
        return PerformanceMetrics(**summary)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_params", "message": str(exc)},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Failed to query stock performance: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": f"查询单股表现失败: {str(exc)}"},
        )
