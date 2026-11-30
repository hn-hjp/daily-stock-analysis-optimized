# -*- coding: utf-8 -*-
"""A2: lightweight backtest evidence chain (run id + four fingerprints).

Borrowed *design* from tick-stock-panel ``backend/app/backtest/evidence.py``:
four SHA-256 classes (data / strategy-config / code / runtime), a combined
reproducibility fingerprint, and three explicit limitations. A sampled
truncate/perturb/repeat look-ahead audit is attached in ``details.lookahead``;
it compares only fields visible at the analysis cutoff and is never a
full-time-point proof. This is a small independent rewrite for DSA — no Tivelo
code and no Parquet archives. A new table only; existing result/summary tables
are untouched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from sqlalchemy import select

from src.core import price_adjustment as pa
from src.storage import BacktestEvidence, Base, DatabaseManager, StockDaily

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[2]

LIMITATIONS = (
    "本次记录四类 SHA-256 指纹，并对最多 3 个分析时点做截断/扰动/重算抽样审计；"
    "仅比较截点前可见字段，不等于全时点无未来数据证明。",
    "行情来自多源 fallback，供应商对历史数据的修订需另行核实；本证据不归档全量行情，"
    "仅标注本次读取的本地标准化快照。",
    "数据指纹标注的是本次读取的本地 stock_daily 快照，不把当前配置的数据源冒充为"
    "历史入库来源；复权口径与数据批次已计入指纹，但不代表交易所原始记录。",
)

CODE_FILES = (
    "src/core/backtest_engine.py",
    "src/core/backtest_lookahead_audit.py",
    "src/core/price_adjustment.py",
    "src/services/backtest_service.py",
    "src/services/backtest_evidence_service.py",
    "src/services/stock_daily_start_resolver.py",
    "src/services/stock_daily_window_resolver.py",
    "src/repositories/backtest_repo.py",
    "src/storage.py",
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class BacktestEvidenceService:
    """Compute, persist and read reproducibility evidence for backtest runs."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    # -- fingerprints ----------------------------------------------------

    def compute_data_fingerprint(self) -> Dict[str, Any]:
        """Hash the whole local daily-bar snapshot in a stable order."""
        digest = hashlib.sha256()
        dates = []
        adjustment_counts: Dict[str, int] = {}
        batches = set()
        count = 0
        with self.db.get_session() as session:
            rows = session.execute(
                select(
                    StockDaily.code,
                    StockDaily.date,
                    StockDaily.open,
                    StockDaily.high,
                    StockDaily.low,
                    StockDaily.close,
                    StockDaily.volume,
                    StockDaily.price_adjustment,
                    StockDaily.source_batch_id,
                ).order_by(StockDaily.code, StockDaily.date)
            ).all()
        for row in rows:
            values = (
                row[0],
                str(row[1])[:10],
                *(row[i] for i in range(2, 7)),
                row[7],
                row[8],
            )
            digest.update(("|".join("" if v is None else str(v) for v in values) + "\n").encode("utf-8"))
            dates.append(str(row[1])[:10])
            key = pa.normalize_adjustment(row[7])
            adjustment_counts[key] = adjustment_counts.get(key, 0) + 1
            if row[8]:
                batches.add(str(row[8]))
            count += 1
        return {
            "data_sha256": digest.hexdigest(),
            "bar_count": count,
            "date_range_start": min(dates) if dates else None,
            "date_range_end": max(dates) if dates else None,
            "adjustment_counts": dict(sorted(adjustment_counts.items())),
            "distinct_source_batches": len(batches),
        }

    def compute_code_fingerprint(self) -> Dict[str, Any]:
        """Hash the source files that determine backtest semantics."""
        digest = hashlib.sha256()
        files: Dict[str, str] = {}
        for relative in CODE_FILES:
            path = APP_ROOT / relative
            try:
                raw = path.read_bytes()
            except OSError:
                files[relative] = "missing"
                digest.update(f"{relative}|missing\n".encode("utf-8"))
                continue
            file_hash = hashlib.sha256(raw).hexdigest()
            files[relative] = file_hash
            digest.update(f"{relative}|{file_hash}\n".encode("utf-8"))
        return {"code_sha256": digest.hexdigest(), "files": files}

    @staticmethod
    def compute_config_fingerprint(parameters: Dict[str, Any]) -> str:
        canonical = json.dumps(
            parameters, sort_keys=True, ensure_ascii=False, default=str
        )
        return _sha256(canonical)

    def resolve_market_context(self, analysis_dates: Optional[Iterable[Any]]) -> Dict[str, Any]:
        """Attach only market-light facts visible at each analysis date."""
        try:
            from src.services.market_light_snapshot_service import MarketLightSnapshotService

            context = MarketLightSnapshotService(self.db).resolve_for_backtest(
                analysis_dates or (), region="cn"
            )
            context["limitation"] = (
                "市场快照是确定性事实证据，不参与评分；仅匹配分析日当天或之前的已落库快照，"
                "历史日期缺快照时保持 unmatched，不用未来数据回填。"
            )
            return context
        except Exception as exc:  # noqa: BLE001 - additive evidence must fail open
            logger.debug("[BacktestEvidence] market context unavailable: %s", exc)
            return {
                "status": "unavailable",
                "region": "cn",
                "covered_dates": 0,
                "entries": [],
                "sha256": None,
                "error": type(exc).__name__,
            }

    @staticmethod
    def compute_runtime_fingerprint() -> Dict[str, Any]:
        versions: Dict[str, str] = {}
        for name in ("pandas", "numpy", "sqlalchemy", "fastapi", "pydantic"):
            try:
                module = __import__(name)
                versions[name] = str(getattr(module, "__version__", "unknown"))
            except Exception:  # noqa: BLE001 - optional dependency metadata
                versions[name] = "unavailable"
        payload = {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "versions": versions,
            "adjustment_write_policy": pa.current_policy(),
            "adjustment_read_policy": pa.current_read_policy(),
            "min_completed_samples": os.getenv("BACKTEST_MIN_COMPLETED_SAMPLES", "30"),
            "min_distinct_trade_dates": os.getenv("BACKTEST_MIN_DISTINCT_TRADE_DATES", "5"),
        }
        return {
            "runtime_sha256": _sha256(json.dumps(payload, sort_keys=True)),
            "runtime": payload,
        }

    # -- persistence -----------------------------------------------------

    def ensure_table(self) -> None:
        """Idempotent: create the evidence table if this process predates it."""
        try:
            Base.metadata.create_all(
                self.db._engine, tables=[BacktestEvidence.__table__], checkfirst=True
            )
        except Exception as exc:  # noqa: BLE001 - evidence must never block a run
            logger.warning("[BacktestEvidence] cannot ensure table: %s", exc)

    def record(
        self,
        *,
        run_id: str,
        parameters: Dict[str, Any],
        stats: Dict[str, Any],
        lookahead: Optional[Dict[str, Any]] = None,
        analysis_dates: Optional[Iterable[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist one evidence row. Returns the payload, or ``None`` on failure."""
        try:
            self.ensure_table()
            data = self.compute_data_fingerprint()
            code = self.compute_code_fingerprint()
            runtime = self.compute_runtime_fingerprint()
            market_context = self.resolve_market_context(analysis_dates)
            config_sha256 = self.compute_config_fingerprint(parameters)
            combined = _sha256(
                "|".join(
                    (
                        data["data_sha256"],
                        config_sha256,
                        code["code_sha256"],
                        runtime["runtime_sha256"],
                        market_context.get("sha256") or "",
                    )
                )
            )
            details = {
                "parameters": parameters,
                "code_files": code["files"],
                "runtime": runtime["runtime"],
                "data_snapshot": {
                    "adjustment_counts": data["adjustment_counts"],
                    "distinct_source_batches": data["distinct_source_batches"],
                },
                "market_context": market_context,
                "lookahead": lookahead
                or {"status": "not_run", "sampled": False, "checks": [], "differences": 0},
            }
            with self.db.session_scope() as session:
                row = BacktestEvidence(
                    run_id=run_id,
                    created_at=datetime.now(),
                    eval_window_days=int(stats.get("applied_eval_window_days") or 0),
                    engine_version=str(parameters.get("engine_version") or ""),
                    processed=int(stats.get("processed") or 0),
                    saved=int(stats.get("saved") or 0),
                    completed=int(stats.get("completed") or 0),
                    insufficient=int(stats.get("insufficient") or 0),
                    errors=int(stats.get("errors") or 0),
                    data_sha256=data["data_sha256"],
                    config_sha256=config_sha256,
                    code_sha256=code["code_sha256"],
                    runtime_sha256=runtime["runtime_sha256"],
                    reproducibility_sha256=combined,
                    bar_count=data["bar_count"],
                    date_range_start=data["date_range_start"],
                    date_range_end=data["date_range_end"],
                    limitations_json=json.dumps(list(LIMITATIONS), ensure_ascii=False),
                    details_json=json.dumps(details, ensure_ascii=False, default=str),
                )
                session.add(row)
                session.flush()
                payload = row.to_dict()
            logger.info(
                "[BacktestEvidence] run_id=%s bars=%s reproducibility_sha256=%s",
                run_id,
                data["bar_count"],
                combined,
            )
            return payload
        except Exception as exc:  # noqa: BLE001 - fail-open: evidence is additive
            logger.warning(
                "[BacktestEvidence] failed to record run_id=%s: %s", run_id, exc
            )
            return None

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Read one evidence row; ``None`` when absent or the table is legacy."""
        if not run_id or len(run_id) > 64:
            return None
        try:
            with self.db.get_session() as session:
                row = session.execute(
                    select(BacktestEvidence).where(BacktestEvidence.run_id == run_id)
                ).scalar_one_or_none()
            return row.to_dict() if row is not None else None
        except Exception as exc:  # noqa: BLE001 - legacy DB without the table
            logger.debug("[BacktestEvidence] lookup failed for %s: %s", run_id, exc)
            return None
