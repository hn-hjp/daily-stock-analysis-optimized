# -*- coding: utf-8 -*-
"""Portfolio CSV import service with extensible parser registry."""

from __future__ import annotations

import hashlib
import io
import logging
import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from data_provider.base import canonical_stock_code
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import (
    PortfolioBusyError,
    PortfolioConflictError,
    PortfolioOversellError,
    PortfolioService,
)

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class CsvParserSpec:
    """CSV parser specification for one broker."""

    broker: str
    aliases: Tuple[str, ...]
    display_name: str
    column_hints: Dict[str, Tuple[str, ...]]


DEFAULT_PARSER_SPECS: Tuple[CsvParserSpec, ...] = (
    CsvParserSpec(
        broker="huatai",
        aliases=(),
        display_name="华泰",
        column_hints={
            "trade_date": ("成交日期", "成交时间", "发生日期", "日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("买卖标志", "买卖方向", "操作"),
            "quantity": ("成交数量", "数量", "成交股数"),
            "price": ("成交均价", "成交价格", "价格", "成交价", "均价"),
            "trade_uid": ("成交编号", "成交序号", "流水号"),
        },
    ),
    CsvParserSpec(
        broker="citic",
        aliases=("zhongxin",),
        display_name="中信",
        column_hints={
            "trade_date": ("发生日期", "成交日期", "日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("买卖方向", "买卖标志", "业务名称"),
            "quantity": ("成交数量", "数量", "成交股数"),
            "price": ("成交价格", "成交均价", "价格", "成交价"),
            "trade_uid": ("合同编号", "成交编号", "委托编号"),
        },
    ),
    CsvParserSpec(
        broker="cmb",
        aliases=("zhaoshang", "cmbchina"),
        display_name="招商",
        column_hints={
            "trade_date": ("日期", "成交日期", "发生日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("交易方向", "买卖方向", "买卖标志"),
            "quantity": ("成交股数", "成交数量", "数量"),
            "price": ("成交价", "成交价格", "成交均价", "均价"),
            "trade_uid": ("流水号", "成交编号", "成交序号"),
        },
    ),
)


# Position-snapshot imports (holdings export) need their own registry: they carry
# no trade side/date, so they are converted into one opening BUY per holding.
_POSITION_EPS = 1e-6

POSITION_SNAPSHOT_SPECS: Dict[str, Dict[str, Any]] = {
    "fangzheng": {
        "display_name": "方正",
        "aliases": ("fz", "founder", "foundersc"),
        "column_aliases": {
            "symbol": ("证券代码", "股票代码", "代码"),
            "name": ("证券名称", "股票名称", "名称"),
            "quantity": ("证券数量", "股票余额", "持仓数量", "当前持仓", "股份余额"),
            "cost_price": ("参考成本价", "成本价", "买入均价", "摊薄成本价", "持仓成本"),
            "last_price": ("当前价", "最新价", "现价"),
            "market_hint": ("交易所名称", "交易市场", "市场"),
        },
    },
}


class PortfolioImportService:
    """Parse broker CSV and commit normalized trade records with dedup."""

    _shared_parser_registry: Dict[str, CsvParserSpec] = {}
    _shared_broker_alias_map: Dict[str, str] = {}
    _shared_registry_initialized: bool = False

    def __init__(
        self,
        *,
        portfolio_service: Optional[PortfolioService] = None,
        repo: Optional[PortfolioRepository] = None,
    ):
        self.portfolio_service = portfolio_service or PortfolioService()
        self.repo = repo or PortfolioRepository()
        self._parser_registry = self.__class__._shared_parser_registry
        self._broker_alias_map = self.__class__._shared_broker_alias_map
        if not self.__class__._shared_registry_initialized:
            self._init_default_parsers()
            self.__class__._shared_registry_initialized = True

    def _init_default_parsers(self) -> None:
        for spec in DEFAULT_PARSER_SPECS:
            self.register_parser(spec)

    def register_parser(self, spec: CsvParserSpec) -> None:
        """Register or replace one broker parser spec."""
        broker = (spec.broker or "").strip().lower()
        if not broker:
            raise ValueError("broker is required")
        new_aliases = tuple(sorted({alias.strip().lower() for alias in spec.aliases if alias}))
        for alias in new_aliases:
            if alias == broker:
                raise ValueError(f"alias '{alias}' cannot be the same as broker id")
            existing_target = self._broker_alias_map.get(alias)
            if existing_target and existing_target != broker:
                raise ValueError(
                    f"alias '{alias}' already registered by broker '{existing_target}'"
                )
        for alias, target in list(self._broker_alias_map.items()):
            if target == broker and alias not in new_aliases:
                self._broker_alias_map.pop(alias, None)
        self._parser_registry[broker] = CsvParserSpec(
            broker=broker,
            aliases=new_aliases,
            display_name=spec.display_name or broker,
            column_hints=dict(spec.column_hints or {}),
        )
        for alias in self._parser_registry[broker].aliases:
            self._broker_alias_map[alias] = broker

    def list_supported_brokers(self) -> List[Dict[str, Any]]:
        """List canonical broker ids and aliases for frontend selector."""
        items: List[Dict[str, Any]] = []
        for broker in sorted(self._parser_registry.keys()):
            aliases = sorted(alias for alias, target in self._broker_alias_map.items() if target == broker)
            items.append(
                {
                    "broker": broker,
                    "aliases": aliases,
                    "display_name": self._parser_registry[broker].display_name,
                }
            )
        return items

    def parse_trade_csv(
        self,
        *,
        broker: str,
        content: bytes,
    ) -> Dict[str, Any]:
        broker_norm = self._normalize_broker(broker)
        parser_spec = self._parser_registry[broker_norm]
        df = self._read_csv(content)

        records: List[Dict[str, Any]] = []
        skipped = 0
        errors: List[str] = []

        for idx, row in df.iterrows():
            try:
                normalized = self._normalize_trade_row(row=row, parser_spec=parser_spec)
            except ValueError as exc:
                # Reject the upload before commit can persist any earlier rows.
                raise ValueError(f"CSV row {int(idx) + 2}: {exc}") from exc
            if normalized is None:
                skipped += 1
                continue
            try:
                # Keep a stable line-level marker so repeated imports of the same
                # file remain idempotent, while identical split fills on separate
                # CSV lines do not collapse into one dedup key.
                normalized["_source_line_number"] = int(idx) + 2
                normalized["dedup_hash"] = self._build_dedup_hash(normalized)
                records.append(normalized)
            except Exception as exc:  # pragma: no cover - defensive path
                skipped += 1
                errors.append(f"row={idx + 1}: {exc}")

        return {
            "broker": broker_norm,
            "record_count": len(records),
            "skipped_count": skipped,
            "error_count": len(errors),
            "records": records,
            "errors": errors[:20],
        }

    def commit_trade_records(
        self,
        *,
        account_id: int,
        broker: str,
        records: List[Dict[str, Any]],
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        broker_norm = self._normalize_broker(broker)

        inserted_count = 0
        duplicate_count = 0
        failed_count = 0
        errors: List[str] = []
        seen_trade_uids: set[str] = set()
        seen_dedup_hashes: set[str] = set()

        for i, record in enumerate(records):
            try:
                for field in ("quantity", "price", "fee", "tax"):
                    value = float(record.get(field, 0.0) or 0.0)
                    if not math.isfinite(value):
                        raise ValueError(f"{field} must be finite")
                trade_uid = (record.get("trade_uid") or "").strip() or None
                dedup_hash = (record.get("dedup_hash") or "").strip()
                if not dedup_hash:
                    dedup_hash = self._build_dedup_hash(record)

                if trade_uid and self.repo.has_trade_uid(account_id, trade_uid):
                    duplicate_count += 1
                    continue
                dedup_hash_to_use: Optional[str] = dedup_hash or None
                if dedup_hash_to_use and self.repo.has_trade_dedup_hash(account_id, dedup_hash_to_use):
                    duplicate_count += 1
                    continue

                if dry_run:
                    if trade_uid and trade_uid in seen_trade_uids:
                        duplicate_count += 1
                        continue
                    if dedup_hash_to_use and dedup_hash_to_use in seen_dedup_hashes:
                        duplicate_count += 1
                        continue
                    inserted_count += 1
                    if trade_uid:
                        seen_trade_uids.add(trade_uid)
                    if dedup_hash_to_use:
                        seen_dedup_hashes.add(dedup_hash_to_use)
                    continue

                trade_date_value = record.get("trade_date")
                if isinstance(trade_date_value, date):
                    trade_date_obj = trade_date_value
                else:
                    trade_date_obj = date.fromisoformat(str(trade_date_value))

                self.portfolio_service.record_trade(
                    account_id=account_id,
                    symbol=str(record["symbol"]),
                    trade_date=trade_date_obj,
                    side=str(record["side"]),
                    quantity=float(record["quantity"]),
                    price=float(record["price"]),
                    fee=float(record.get("fee", 0.0) or 0.0),
                    tax=float(record.get("tax", 0.0) or 0.0),
                    market=record.get("market"),
                    currency=record.get("currency"),
                    trade_uid=trade_uid,
                    dedup_hash=dedup_hash_to_use,
                    note=(record.get("note") or "").strip() or f"csv_import:{broker_norm}",
                )
                inserted_count += 1
            except PortfolioConflictError:
                duplicate_count += 1
            except PortfolioOversellError as exc:
                failed_count += 1
                errors.append(f"idx={i}: {exc}")
            except PortfolioBusyError as exc:
                failed_count += 1
                errors.append(f"idx={i}: portfolio_busy: {exc}")
            except Exception as exc:
                failed_count += 1
                errors.append(f"idx={i}: {exc}")

        return {
            "account_id": account_id,
            "record_count": len(records),
            "inserted_count": inserted_count,
            "duplicate_count": duplicate_count,
            "failed_count": failed_count,
            "dry_run": bool(dry_run),
            "errors": errors[:20],
        }

    def _normalize_broker(self, value: str) -> str:
        broker = (value or "").strip().lower()
        broker = self._broker_alias_map.get(broker, broker)
        if broker not in self._parser_registry:
            supported = ", ".join(sorted(self._parser_registry.keys()))
            raise ValueError(f"broker must be one of: {supported}")
        return broker

    # ------------------------------------------------------------------
    # Position snapshot import (holdings export, e.g. 方正 资金股份查询.xls)
    # ------------------------------------------------------------------
    def list_position_snapshot_brokers(self) -> List[Dict[str, Any]]:
        return [
            {
                "broker": broker,
                "aliases": sorted(spec.get("aliases") or ()),
                "display_name": spec.get("display_name") or broker,
            }
            for broker, spec in sorted(POSITION_SNAPSHOT_SPECS.items())
        ]

    def _normalize_snapshot_broker(self, value: str) -> str:
        broker = (value or "").strip().lower()
        for canonical, spec in POSITION_SNAPSHOT_SPECS.items():
            if broker == canonical or broker in tuple(spec.get("aliases") or ()):
                return canonical
        supported = ", ".join(sorted(POSITION_SNAPSHOT_SPECS.keys()))
        raise ValueError(f"position snapshot broker must be one of: {supported}")

    def parse_position_snapshot(self, *, broker: str, content: bytes) -> Dict[str, Any]:
        """Parse a broker holdings export into opening-position rows.

        Broker exports of this kind carry no trade side/date, so each row becomes
        one opening BUY (quantity x reference cost) at commit time.
        """
        broker_norm = self._normalize_snapshot_broker(broker)
        spec = POSITION_SNAPSHOT_SPECS[broker_norm]
        text = self._decode_plain_text(content)
        if not text.strip():
            raise ValueError("position snapshot file is empty")

        table = [line.split("\t") for line in text.splitlines()]
        header_index, columns = self._locate_snapshot_header(table, spec["column_aliases"])

        records: List[Dict[str, Any]] = []
        skipped = 0
        errors: List[str] = []
        warnings: List[str] = []

        for offset, cells in enumerate(table[header_index + 1:], start=header_index + 2):
            if not any(str(cell).strip() for cell in cells):
                continue
            symbol_raw = self._snapshot_cell(cells, columns, "symbol")
            symbol = canonical_stock_code(symbol_raw)
            if not symbol or not re.fullmatch(r"[A-Za-z0-9.\-]+", symbol):
                skipped += 1
                continue
            quantity = self._parse_float(self._snapshot_cell(cells, columns, "quantity"), field="quantity")
            if quantity is None or quantity <= _POSITION_EPS:
                skipped += 1
                continue
            cost_raw = self._snapshot_cell(cells, columns, "cost_price")
            cost_price = self._parse_float(cost_raw, field="cost_price")
            if cost_price is None:
                errors.append(
                    f"row {offset}: {symbol} 缺少可用成本价（{cost_raw or '空'}），已跳过，请手工录入该标的"
                )
                continue
            if cost_price < 0:
                # Broker "摊薄成本价" goes negative once realized profits repay the position.
                # DSA tracks cost carry-over, so a negative basis is stored as zero cost
                # (the position counts as fully paid back, P/L = full market value).
                warnings.append(
                    f"row {offset}: {symbol} 参考成本价为负（{cost_raw}，券商摊薄成本），已按 0 成本导入，"
                    "页面按“已回本”展示"
                )
                cost_price = 0.0
            last_price = self._parse_float(self._snapshot_cell(cells, columns, "last_price"), field="last_price")
            records.append(
                {
                    "symbol": symbol,
                    "name": self._snapshot_cell(cells, columns, "name") or None,
                    "quantity": float(quantity),
                    "cost_price": float(cost_price),
                    "last_price": float(last_price) if last_price is not None else None,
                    "market": self._snapshot_market(self._snapshot_cell(cells, columns, "market_hint")),
                    "currency": "CNY",
                    "source_line": offset,
                }
            )

        return {
            "broker": broker_norm,
            "record_count": len(records),
            "skipped_count": skipped,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "records": records,
            "errors": errors[:20],
            "warnings": warnings[:20],
        }

    def commit_position_snapshot(
        self,
        *,
        account_id: int,
        broker: str,
        records: List[Dict[str, Any]],
        as_of: date,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Convert snapshot rows into opening BUY trades with idempotent UIDs.

        Holdings already present in the account are skipped on purpose: re-importing
        a snapshot must never double an existing position.
        """
        broker_norm = self._normalize_snapshot_broker(broker)
        existing = self._current_position_quantities(account_id)

        inserted = 0
        skipped_existing = 0
        duplicate = 0
        failed = 0
        errors: List[str] = []

        for i, record in enumerate(records):
            try:
                symbol = str(record.get("symbol") or "").strip()
                quantity = float(record.get("quantity") or 0.0)
                cost_price = float(record.get("cost_price") or 0.0)
                if not symbol or quantity <= _POSITION_EPS or cost_price < 0:
                    failed += 1
                    errors.append(f"idx={i}: invalid snapshot row")
                    continue
                if existing.get(symbol, 0.0) > _POSITION_EPS:
                    skipped_existing += 1
                    continue
                trade_uid = f"position-snapshot:{broker_norm}:{symbol}:{as_of.isoformat()}"
                if self.repo.has_trade_uid(account_id, trade_uid):
                    duplicate += 1
                    continue
                if dry_run:
                    inserted += 1
                    existing[symbol] = quantity
                    continue
                self.portfolio_service.record_trade(
                    account_id=account_id,
                    symbol=symbol,
                    trade_date=as_of,
                    side="buy",
                    quantity=quantity,
                    price=cost_price,
                    fee=0.0,
                    tax=0.0,
                    market=record.get("market") or "cn",
                    currency=record.get("currency") or "CNY",
                    trade_uid=trade_uid,
                    note=f"position_snapshot:{broker_norm}",
                )
                inserted += 1
                existing[symbol] = quantity
            except PortfolioConflictError:
                duplicate += 1
            except Exception as exc:
                failed += 1
                errors.append(f"idx={i}: {exc}")

        return {
            "account_id": account_id,
            "broker": broker_norm,
            "as_of": as_of.isoformat(),
            "record_count": len(records),
            "inserted_count": inserted,
            "skipped_existing_count": skipped_existing,
            "duplicate_count": duplicate,
            "failed_count": failed,
            "dry_run": bool(dry_run),
            "errors": errors[:20],
        }

    def _current_position_quantities(self, account_id: int) -> Dict[str, float]:
        try:
            snapshot = self.portfolio_service.get_portfolio_snapshot(
                account_id=account_id,
                cost_method="fifo",
                include_realtime=False,
                read_only=True,
            )
        except Exception as exc:
            raise ValueError(f"无法读取账户现有持仓，已中止导入: {exc}") from exc
        quantities: Dict[str, float] = {}
        for account in snapshot.get("accounts", []):
            for position in account.get("positions", []) or []:
                symbol = str(position.get("symbol") or "").strip()
                if symbol:
                    quantities[symbol] = float(position.get("quantity") or 0.0)
        return quantities

    @staticmethod
    def _snapshot_cell(cells: List[str], columns: Dict[str, int], key: str) -> str:
        index = columns.get(key)
        if index is None or index >= len(cells):
            return ""
        return PortfolioImportService._clean_snapshot_cell(cells[index])

    @staticmethod
    def _clean_snapshot_cell(value: Any) -> str:
        text = str(value if value is not None else "").strip()
        if text.startswith("="):
            text = text[1:].strip()
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1]
        return text.replace("\ufeff", "").strip()

    @staticmethod
    def _decode_plain_text(content: bytes) -> str:
        for encoding in ("utf-8-sig", "gbk", "gb18030", "utf-16"):
            try:
                return content.decode(encoding)
            except (UnicodeDecodeError, UnicodeError):
                continue
        raise ValueError("无法识别文件编码（支持 UTF-8 / GBK / GB18030）")

    @staticmethod
    def _locate_snapshot_header(
        table: List[List[str]],
        aliases: Dict[str, Tuple[str, ...]],
    ) -> Tuple[int, Dict[str, int]]:
        for row_index, cells in enumerate(table):
            cleaned = [PortfolioImportService._clean_snapshot_cell(cell) for cell in cells]
            if not cleaned:
                continue
            columns: Dict[str, int] = {}
            for key, names in aliases.items():
                for name in names:
                    if name in cleaned:
                        columns[key] = cleaned.index(name)
                        break
            # A usable header must expose both the security code and a holding size.
            if "symbol" in columns and "quantity" in columns:
                return row_index, columns
        raise ValueError("未找到持仓表头（需要包含“证券代码”和“证券数量/股票余额”列）")

    @staticmethod
    def _snapshot_market(hint: str) -> str:
        text = (hint or "").upper()
        if "港" in text or "HK" in text:
            return "hk"
        if "美" in text or "US" in text or "NASDAQ" in text:
            return "us"
        return "cn"

    @staticmethod
    def _read_csv(content: bytes) -> pd.DataFrame:
        for encoding in ("utf-8-sig", "gbk", "gb18030"):
            try:
                return pd.read_csv(
                    io.BytesIO(content),
                    encoding=encoding,
                    dtype=str,
                    keep_default_na=False,
                )
            except UnicodeDecodeError:
                continue
        return pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)

    def _normalize_trade_row(
        self,
        *,
        row: Any,
        parser_spec: CsvParserSpec,
    ) -> Optional[Dict[str, Any]]:
        broker_hints = parser_spec.column_hints

        trade_date_raw = self._pick(
            row,
            *(broker_hints.get("trade_date") or ()),
            "成交日期",
            "发生日期",
            "日期",
            "成交时间",
        )
        trade_date_obj = self._parse_date(trade_date_raw)
        if trade_date_obj is None:
            return None

        symbol_raw = self._pick(
            row,
            *(broker_hints.get("symbol") or ()),
            "证券代码",
            "股票代码",
            "代码",
        )
        symbol = canonical_stock_code(str(symbol_raw or "").strip())
        if not symbol:
            return None

        side_raw = self._pick(
            row,
            *(broker_hints.get("side") or ()),
            "买卖标志",
            "买卖方向",
            "交易方向",
            "业务名称",
            "操作",
        )
        side = self._normalize_side(side_raw)
        if side is None:
            return None

        quantity = self._parse_float(
            self._pick(row, *(broker_hints.get("quantity") or ()), "成交数量", "数量", "成交股数", skip_nan=False),
            field="quantity",
        )
        price = self._parse_float(
            self._pick(row, *(broker_hints.get("price") or ()), "成交均价", "成交价格", "价格", "成交价", "均价", skip_nan=False),
            field="price",
        )
        if quantity is None or quantity <= 0 or price is None or price <= 0:
            return None

        fee = 0.0
        for col in ("手续费", "佣金", "交易费", "规费", "过户费"):
            value = self._parse_float(self._pick(row, col, skip_nan=False), field=col)
            if value is not None:
                fee += value

        tax = 0.0
        for col in ("印花税", "税费", "其他税费"):
            value = self._parse_float(self._pick(row, col, skip_nan=False), field=col)
            if value is not None:
                tax += value

        for field, value in (("fee", fee), ("tax", tax)):
            if not math.isfinite(value):
                raise ValueError(f"{field} must be finite")

        trade_uid = self._pick(
            row,
            *(broker_hints.get("trade_uid") or ()),
            "成交编号",
            "成交序号",
            "合同编号",
            "委托编号",
            "流水号",
        )
        currency = self._pick(row, "币种", "货币")

        return {
            "trade_date": trade_date_obj,
            "symbol": symbol,
            "side": side,
            "quantity": float(quantity),
            "price": float(price),
            "fee": float(fee),
            "tax": float(tax),
            "trade_uid": (str(trade_uid).strip() if trade_uid is not None else None) or None,
            "currency": (str(currency).strip().upper() if currency is not None else None) or None,
        }

    @staticmethod
    def _pick(row: Any, *candidates: str, skip_nan: bool = True) -> Any:
        for name in candidates:
            if name in row.index:
                value = row.get(name)
                if value is not None and str(value).strip() != "" and (not skip_nan or str(value).strip().lower() != "nan"):
                    return value
        return None

    @staticmethod
    def _parse_float(value: Any, *, field: str) -> Optional[float]:
        if value is None:
            return None
        text = str(value).strip().replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        if not math.isfinite(number):
            raise ValueError(f"{field} must be finite")
        return number

    @staticmethod
    def _parse_date(value: Any) -> Optional[date]:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() == "nan":
            return None
        parsed = pd.to_datetime(text, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.date()

    @staticmethod
    def _normalize_side(value: Any) -> Optional[str]:
        text = str(value or "").strip().lower()
        if not text:
            return None
        compact = text.replace(" ", "")
        buy_exact = {"buy", "b", "买", "买入", "证券买入", "普通买入"}
        sell_exact = {"sell", "s", "卖", "卖出", "证券卖出", "普通卖出"}
        if compact in buy_exact:
            return "buy"
        if compact in sell_exact:
            return "sell"
        if "买入" in compact or compact.startswith("买"):
            return "buy"
        if "卖出" in compact or compact.startswith("卖"):
            return "sell"
        return None

    @staticmethod
    def _build_dedup_hash(record: Dict[str, Any]) -> str:
        payload = "|".join(
            [
                str(record.get("trade_date") or ""),
                str(record.get("symbol") or ""),
                str(record.get("side") or ""),
                f"{float(record.get('quantity', 0.0)):.8f}",
                f"{float(record.get('price', 0.0)):.8f}",
                f"{float(record.get('fee', 0.0)):.8f}",
                f"{float(record.get('tax', 0.0)):.8f}",
                str(record.get("currency") or ""),
                str(record.get("_source_line_number") or record.get("source_line_number") or ""),
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
