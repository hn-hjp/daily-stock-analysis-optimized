# -*- coding: utf-8 -*-
"""B1 guardian persistence: publish a baseline, then verify read-only."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import select

from src.core.portfolio_guardian import BaselineSnapshot, verify_baseline
from src.storage import Base, DatabaseManager, PortfolioGuardianBaseline

logger = logging.getLogger(__name__)


class PortfolioGuardianService:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def ensure_table(self) -> None:
        try:
            Base.metadata.create_all(
                self.db._engine,
                tables=[PortfolioGuardianBaseline.__table__],
                checkfirst=True,
            )
        except Exception as exc:  # noqa: BLE001 - additive diagnostic
            logger.warning("[Guardian] cannot ensure table: %s", exc)

    def publish(
        self,
        *,
        code: str,
        strategy: str,
        params: Dict[str, Any],
        metrics: Dict[str, Any],
        data_sha256: Optional[str],
        baseline_bar_count: int = 0,
    ) -> Dict[str, Any]:
        self.ensure_table()
        baseline = BaselineSnapshot(
            code=code,
            strategy=strategy,
            params=dict(params),
            metrics=dict(metrics),
            data_sha256=data_sha256,
            published_at=datetime.now(),
            bar_count=int(baseline_bar_count or 0),
        )
        with self.db.session_scope() as session:
            row = session.execute(
                select(PortfolioGuardianBaseline).where(
                    PortfolioGuardianBaseline.code == code,
                    PortfolioGuardianBaseline.strategy == strategy,
                )
            ).scalar_one_or_none()
            if row is None:
                row = PortfolioGuardianBaseline(code=code, strategy=strategy)
                session.add(row)
            row.params_json = json.dumps(baseline.params, ensure_ascii=False, sort_keys=True)
            row.metrics_json = json.dumps(baseline.metrics, ensure_ascii=False, sort_keys=True)
            row.data_sha256 = baseline.data_sha256
            row.baseline_bar_count = int(baseline_bar_count or 0)
            row.published_at = baseline.published_at
            session.flush()
        return {
            "code": code,
            "strategy": strategy,
            "baseline_fingerprint": baseline.fingerprint(),
            "published_at": baseline.published_at.isoformat(),
        }

    def get(self, code: str, strategy: str) -> Optional[BaselineSnapshot]:
        try:
            with self.db.get_session() as session:
                row = session.execute(
                    select(PortfolioGuardianBaseline).where(
                        PortfolioGuardianBaseline.code == code,
                        PortfolioGuardianBaseline.strategy == strategy,
                    )
                ).scalar_one_or_none()
            if row is None:
                return None
            return BaselineSnapshot(
                code=row.code,
                strategy=row.strategy,
                params=json.loads(row.params_json) if row.params_json else {},
                metrics=json.loads(row.metrics_json) if row.metrics_json else {},
                data_sha256=row.data_sha256,
                published_at=row.published_at,
                bar_count=row.baseline_bar_count,
            )
        except Exception as exc:  # noqa: BLE001 - legacy DB without table
            logger.debug("[Guardian] lookup failed: %s", exc)
            return None

    def verify(
        self,
        *,
        code: str,
        strategy: str,
        current_metrics: Dict[str, Any],
        current_data_sha256: Optional[str],
        current_bar_count: Optional[int] = None,
        tolerance_pct: float = 1.0,
    ) -> Dict[str, Any]:
        baseline = self.get(code, strategy)
        if baseline is None:
            return {
                "ok": False,
                "status": "no_baseline",
                "reason": "该标的/策略尚未发布守护基线",
                "feedback_to_weights": False,
            }
        return verify_baseline(
            baseline,
            current_metrics=current_metrics,
            current_data_sha256=current_data_sha256,
            current_bar_count=current_bar_count,
            baseline_bar_count=baseline.bar_count,
            tolerance_pct=tolerance_pct,
        )
