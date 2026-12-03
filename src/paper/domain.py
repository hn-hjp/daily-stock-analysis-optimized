# -*- coding: utf-8 -*-
"""模拟盘域模块（移植自 tick-stock-panel app/strategy/paper.py）。

虚拟资金 + 真实行情价格的模拟撮合，不接券商、不做实盘。

移植说明：
- 原版以 parquet 日K/复权因子为行情底座；DSA 统一走 SQLite（``stock_daily`` /
  ``adj_factor``），故行情读取收敛到 ``bar_lookup`` / ``factor_lookup`` 两个钩子，
  单测可整体替换，不触网不触库。
- 原版 ``cn_now`` / ``cn_today`` 来自 app.market_time；DSA 用 Asia/Shanghai 现算。
- 账务口径、撮合规则、费用模型、T+1、涨跌停、顺延、除权、幂等结算与统计口径
  与原版保持一致（详见 docs/paper-trading-port.md）。

账务正确性原则：fills.jsonl 成交台账是唯一事实源（append-only），持仓/现金/净值
全部可由台账重放推导；修复一律以追加记录表达（除权 corp_action / 冲正），
不改历史行。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import uuid
from datetime import date as _date
from datetime import datetime, time as _time, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CN_TZ = timezone(timedelta(hours=8))

# 单进程内全部写操作互斥（API 下单 / 行情钩子撮合 / 盘后结算共用一把锁）
PAPER_LOCK = threading.RLock()

# 费用默认值 — 与 DSA 回测引擎同名同默认值
DEFAULT_COMMISSION_PCT = 0.00025   # 双边佣金 万2.5
MIN_COMMISSION = 5.0               # 佣金最低 5 元
DEFAULT_STAMP_TAX_PCT = 0.001      # 印花税，仅卖出
DEFAULT_SLIPPAGE_BPS = 5.0         # 滑点（bps）

MAX_POSTPONE_DAYS = 3              # 顺延上限：连续 N 个交易日无法成交自动过期
_SESSION_OPEN = _time(9, 30)
_SESSION_CLOSE = _time(15, 0)
LOT_SIZE = 100
MAX_POSITION_SYMBOLS = 50
DEFAULT_ACCOUNT_ID = "default"
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_MIGRATION_DONE = False


# ── 时间 ────────────────────────────────────────────────
def cn_now() -> datetime:
    return datetime.now(CN_TZ)


def cn_today() -> _date:
    return cn_now().date()


def _now_iso() -> str:
    return cn_now().isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"


# ── 原子写 ──────────────────────────────────────────────
def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ── 代码归一 ────────────────────────────────────────────
def normalize_symbol(symbol: str) -> str:
    """统一成 DSA 库内的 6 位裸码（600519 / 000338 / 159272）。"""
    raw = (symbol or "").strip().upper()
    if not raw:
        return ""
    try:
        from data_provider.base import normalize_stock_code

        return normalize_stock_code(raw)
    except Exception:  # noqa: BLE001 - 归一器不可用时退化为原样（带后缀也照存）
        return raw


def guess_asset_type(symbol: str) -> str:
    """6 位码前缀推断资产类型（ETF 与股票同用日K，仅影响涨跌停与小数位）。"""
    code = normalize_symbol(symbol)
    if code[:3] in ("510", "511", "512", "513", "515", "516", "517", "518", "588") or code[:3] in (
        "159",
        "150",
        "160",
        "161",
        "162",
        "163",
        "164",
        "165",
        "166",
        "167",
        "168",
        "169",
    ):
        return "etf"
    return "stock"


# ── 行情底座（可替换钩子）──────────────────────────────
def _raw_multiplier(symbol: str, day: _date) -> float:
    """库内价格为前复权时的折算系数。

    DSA ``stock_daily`` 多为前复权（price_adjustment=forward），前复权序列的
    最近一日即等于不复权价；历史日与之的差异由复权口径决定。实测 ``adj_factor``
    与 ``stock_daily`` 的复权基准并不总是同源，强行按因子比值换算会引入
    0.9x 级别的系统性偏差，因此这里**不换算**（返回 1.0），并以此口径记账，
    文档中明确「按库内价格记账，不做二次复权换算」。

    若后续数据源统一为不复权（price_adjustment=none），此函数自然无影响。
    """
    return 1.0


def _pick_raw_row(rows: list, symbol: str, day: _date) -> Optional[dict]:
    """从一段日线里取「目标日 + 不复权优先」的那一行。

    DSA 同一天可能同时存在 forward / none 两条记录（不同数据源），必须先按
    日期收敛到目标日，再在当日记录里挑不复权的一条，避免混到别的日期的价格。
    """
    if not rows:
        return None
    target = max(getattr(r, "date", None) for r in rows)
    same_day = [r for r in rows if getattr(r, "date", None) == target]
    row = next(
        (r for r in same_day if (getattr(r, "price_adjustment", None) or "").lower() in ("none", "")),
        same_day[0],
    )
    if row.open is None or row.close is None:
        return None
    adj = (getattr(row, "price_adjustment", None) or "").lower()
    mult = _raw_multiplier(symbol, target) if adj in ("forward", "qfq", "hfq", "backward") else 1.0
    return {
        "open": round(float(row.open) * mult, 4),
        "close": round(float(row.close) * mult, 4),
        "date": target,
        "_adj_mult": mult,
    }


def _db_bar(symbol: str, asset_type: str, day: _date) -> Optional[dict]:
    """读某标的某日 raw OHLC（不复权口径）。缺失返回 None。"""
    code = normalize_symbol(symbol)
    try:
        from src.storage import DatabaseManager

        rows = DatabaseManager().get_data_range(code, day, day)
        if not rows:
            alt = code + (".SH" if code.startswith(("6", "5", "9")) else ".SZ")
            rows = DatabaseManager().get_data_range(alt, day, day)
        return _pick_raw_row(rows, code, day)
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper read_daily_bar failed %s %s: %s", symbol, day, exc)
        return None


def _db_prev_close(symbol: str, asset_type: str, day: _date) -> Optional[float]:
    code = normalize_symbol(symbol)
    try:
        from src.storage import DatabaseManager

        start = day - timedelta(days=30)
        rows = DatabaseManager().get_data_range(code, start, day - timedelta(days=1))
        if not rows:
            alt = code + (".SH" if code.startswith(("6", "5", "9")) else ".SZ")
            rows = DatabaseManager().get_data_range(alt, start, day - timedelta(days=1))
        if not rows:
            return None
        picked = _pick_raw_row(rows, code, day)
        return float(picked["close"]) if picked and picked["close"] > 0 else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper prev_close failed %s: %s", symbol, exc)
        return None


def _db_index_close(day: _date) -> Optional[float]:
    try:
        from src.storage import DatabaseManager

        for code in ("000300.SH", "000300"):
            rows = DatabaseManager().get_data_range(code, day, day)
            if rows and rows[0].close and rows[0].close > 0:
                return float(rows[0].close)
            alt = code if code == "000300" else "000300.SZ"
            rows = DatabaseManager().get_data_range(alt, day, day)
            if rows and rows[0].close and rows[0].close > 0:
                return float(rows[0].close)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper index close read failed: %s", exc)
        return None


def _db_factor(symbol: str, asset_type: str, day: _date) -> Optional[float]:
    """day 相对上一交易日的除权比例（DSA adj_factor 为累计因子，取比值）。

    默认关闭（``PAPER_ADJ_FACTOR_ENABLED=true`` 才启用）：DSA 的 adj_factor 与
    stock_daily 的复权基准不保证同源，盲目换算会错误放大/缩小持仓。开启前请在
    目标标的上用「除权日前后价格 × 因子」人工核对一次。
    """
    if os.getenv("PAPER_ADJ_FACTOR_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
        return None
    if asset_type == "etf":
        return None
    try:
        from src.services.adj_factor_service import AdjFactorService

        svc = AdjFactorService()
        today = svc.latest_factor(normalize_symbol(symbol), day)
        prev = svc.latest_factor(normalize_symbol(symbol), day - timedelta(days=1))
        if today is None or prev in (None, 0):
            return None
        ratio = float(today) / float(prev)
        if ratio <= 0 or abs(ratio - 1.0) < 1e-9:
            return None
        return ratio
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper factor read failed %s: %s", symbol, exc)
        return None


# 单测可替换：bar_lookup(symbol, asset_type, day) / prev_close_lookup / index_close_lookup / factor_lookup
BAR_LOOKUP: Callable[[str, str, _date], Optional[dict]] = _db_bar
PREV_CLOSE_LOOKUP: Callable[[str, str, _date], Optional[float]] = _db_prev_close
INDEX_CLOSE_LOOKUP: Callable[[_date], Optional[float]] = _db_index_close
FACTOR_LOOKUP: Callable[[str, str, _date], Optional[float]] = _db_factor


# ── 路径与账户目录 ──────────────────────────────────────
def default_data_dir() -> Path:
    """DSA data 目录（与主库同目录），可用 PAPER_DATA_DIR 覆盖。"""
    env = os.getenv("PAPER_DATA_DIR")
    if env:
        return Path(env)
    try:
        from src.config import get_config

        return Path(get_config().database_path).expanduser().parent
    except Exception:  # noqa: BLE001
        return Path(__file__).resolve().parents[2] / "data"


def validate_account_id(account_id: str) -> str:
    if not isinstance(account_id, str) or not _ACCOUNT_ID_RE.match(account_id or ""):
        raise ValueError(f"账户 ID 非法（仅限字母数字下划线短横线，≤32 字符）: {account_id!r}")
    return account_id


def accounts_base(data_dir: Path) -> Path:
    return Path(data_dir) / "paper" / "accounts"


def _migrate_legacy(data_dir: Path) -> None:
    legacy = Path(data_dir) / "paper"
    base = accounts_base(data_dir)
    if not (legacy / "account.json").exists() or base.exists():
        return
    dest = base / DEFAULT_ACCOUNT_ID
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("account.json", "orders", "fills.jsonl", "positions.json", "nav", "auto_rules"):
            src = legacy / name
            if src.exists():
                shutil.move(str(src), str(dest / name))
        logger.info("paper: 旧单账户数据已迁移到 %s", dest)
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper 旧数据迁移失败（下次重试）: %s", exc)
        try:
            if dest.exists() and not (dest / "account.json").exists():
                shutil.rmtree(dest, ignore_errors=True)
                if not any(base.iterdir()):
                    base.rmdir()
        except Exception:  # noqa: BLE001
            pass


def _root(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    global _MIGRATION_DONE
    if not _MIGRATION_DONE:
        _migrate_legacy(data_dir)
        _MIGRATION_DONE = True
    d = accounts_base(data_dir) / validate_account_id(account_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _orders_dir(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    d = _root(data_dir, account_id) / "orders"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _nav_dir(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    d = _root(data_dir, account_id) / "nav"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _order_sort_key(order: dict) -> tuple:
    return (order.get("created_at", ""), order.get("id", ""))


# ── 账户 ────────────────────────────────────────────────
def get_account(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Optional[dict]:
    p = _root(data_dir, account_id) / "account.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper account load failed: %s", exc)
        return None


def create_account(
    data_dir: Path,
    initial_cash: float,
    *,
    account_id: str = DEFAULT_ACCOUNT_ID,
    name: Optional[str] = None,
    commission_pct: float = DEFAULT_COMMISSION_PCT,
    stamp_tax_pct: float = DEFAULT_STAMP_TAX_PCT,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    queue_limit_orders: bool = False,
) -> dict:
    """创建账户（同 id 已存在则原样返回，不覆盖 — 幂等）。"""
    validate_account_id(account_id)
    with PAPER_LOCK:
        existing = get_account(data_dir, account_id)
        if existing is not None:
            return existing
        if isinstance(initial_cash, bool) or not isinstance(initial_cash, (int, float)) or initial_cash <= 0:
            raise ValueError("初始资金必须是正数")
        acc = {
            "id": account_id,
            "name": (name or "").strip() or account_id,
            "initial_cash": float(initial_cash),
            "cash": float(initial_cash),
            "commission_pct": float(commission_pct),
            "stamp_tax_pct": float(stamp_tax_pct),
            "slippage_bps": float(slippage_bps),
            "queue_limit_orders": bool(queue_limit_orders),
            "status": "active",
            "created_at": _now_iso(),
        }
        atomic_write_text(_root(data_dir, account_id) / "account.json", json.dumps(acc, ensure_ascii=False, indent=2))
        return acc


def save_account(data_dir: Path, acc: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    atomic_write_text(_root(data_dir, account_id) / "account.json", json.dumps(acc, ensure_ascii=False, indent=2))


def list_account_ids(data_dir: Path) -> List[str]:
    base = accounts_base(data_dir)
    if not base.exists():
        return []
    out: List[Tuple[str, str]] = []
    for p in base.glob("*/account.json"):
        try:
            acc = json.loads(p.read_text(encoding="utf-8"))
            out.append((acc.get("created_at", ""), acc.get("id", p.parent.name)))
        except Exception:  # noqa: BLE001
            continue
    return [aid for _, aid in sorted(out)]


def resolve_account_id(data_dir: Path, account_id: Optional[str] = None) -> str:
    """Resolve the account used when the caller omits ``account_id``.

    The API historically defaulted to ``"default"`` even when the real account
    was named e.g. ``"dx-hjp"``, which produced spurious 404s. Resolution order:

    1. explicit non-``default`` id;
    2. ``PAPER_DEFAULT_ACCOUNT_ID`` when that account exists;
    3. an existing ``default`` account (backward compatible);
    4. the only existing account;
    5. the most recently created account.

    When no account exists yet, the historical ``"default"`` is returned so
    callers still get the existing ``paper_account_not_found`` error.
    """
    explicit = (account_id or "").strip()
    if explicit and explicit != DEFAULT_ACCOUNT_ID:
        return validate_account_id(explicit)

    configured = (os.getenv("PAPER_DEFAULT_ACCOUNT_ID") or "").strip()
    if configured:
        try:
            configured = validate_account_id(configured)
        except ValueError as exc:
            logger.warning("paper: ignore invalid PAPER_DEFAULT_ACCOUNT_ID: %s", exc)
        else:
            if (accounts_base(data_dir) / configured / "account.json").exists():
                return configured

    if (accounts_base(data_dir) / DEFAULT_ACCOUNT_ID / "account.json").exists():
        return DEFAULT_ACCOUNT_ID

    ids = list_account_ids(data_dir)
    if ids:
        return ids[-1]
    return explicit or DEFAULT_ACCOUNT_ID


def list_accounts(data_dir: Path) -> List[dict]:
    out: List[dict] = []
    for aid in list_account_ids(data_dir):
        acc = get_account(data_dir, aid)
        if acc is None:
            continue
        nav = load_nav(data_dir, aid)
        out.append(
            {
                "id": acc["id"],
                "name": acc.get("name", acc["id"]),
                "status": acc.get("status", "active"),
                "initial_cash": acc.get("initial_cash"),
                "cash": acc.get("cash"),
                "latest_nav": nav[-1]["nav"] if nav else acc.get("cash"),
                "created_at": acc.get("created_at"),
            }
        )
    return out


def update_settings(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID, **fields) -> dict:
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            raise ValueError("尚未创建模拟账户")
        if "queue_limit_orders" in fields and fields["queue_limit_orders"] is not None:
            acc["queue_limit_orders"] = bool(fields["queue_limit_orders"])
        for key, lo, hi in (
            ("commission_pct", 0.0, 0.01),
            ("stamp_tax_pct", 0.0, 0.05),
            ("slippage_bps", 0.0, 200.0),
        ):
            v = fields.get(key)
            if v is None:
                continue
            v = float(v)
            if not (lo <= v <= hi):
                raise ValueError(f"{key} 超出合理范围 ({lo}~{hi})")
            acc[key] = v
        save_account(data_dir, acc, account_id)
        return acc


def delete_account(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID, *, force: bool = False) -> Tuple[Optional[dict], Optional[str]]:
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            return None, "账户不存在"
        positions = load_positions(data_dir, account_id)
        holdings = sum(1 for p in positions.values() if p["qty"] > 0)
        pending = sum(1 for o in load_orders(data_dir, account_id) if o["status"] == "pending")
        if (holdings or pending) and not force:
            detail = " 与 ".join(
                s
                for s in (
                    f"{holdings} 个持仓标的" if holdings else "",
                    f"{pending} 张待成交订单" if pending else "",
                )
                if s
            )
            return None, f"账户仍有 {detail}，确认删除需 force=true"
        root = accounts_base(data_dir) / validate_account_id(account_id)
        if root.exists():
            shutil.rmtree(root)
        return {"holdings": holdings, "pending_orders": pending}, None


# ── 费用（纯函数）──────────────────────────────────────
def apply_slippage(price: float, side: str, slippage_bps: float) -> float:
    adj = price * (1 + slippage_bps / 10000.0) if side == "buy" else price * (1 - slippage_bps / 10000.0)
    return round(max(adj, 0.01), 4)


def buy_fee(qty: int, price: float, commission_pct: float) -> float:
    return round(max(qty * price * commission_pct, MIN_COMMISSION), 2)


def sell_fee(qty: int, price: float, commission_pct: float, stamp_tax_pct: float) -> float:
    return round(max(qty * price * commission_pct, MIN_COMMISSION) + qty * price * stamp_tax_pct, 2)


# ── 涨跌停（纯函数）───────────────────────────────────
def limit_pct(symbol: str, asset_type: str) -> float:
    if asset_type == "etf":
        return 0.10
    code = normalize_symbol(symbol)
    if code.startswith(("300", "301", "302", "688", "689")):
        return 0.20
    if code.startswith(("43", "83", "87", "92")):
        return 0.30
    return 0.10


def limit_prices(prev_close: float, symbol: str, asset_type: str) -> Tuple[float, float]:
    pct = limit_pct(symbol, asset_type)
    digits = 3 if asset_type == "etf" else 2
    return round(prev_close * (1 + pct), digits), round(prev_close * (1 - pct), digits)


# ── 数量（纯函数）──────────────────────────────────────
def normalize_qty(qty: int) -> int:
    return int(qty // LOT_SIZE) * LOT_SIZE


def qty_from_amount(amount: float, ref_price: float) -> int:
    if ref_price <= 0:
        return 0
    return normalize_qty(int(amount / ref_price))


# ── 订单 ────────────────────────────────────────────────
def load_orders(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> List[dict]:
    out: List[dict] = []
    for f in sorted(_orders_dir(data_dir, account_id).glob("order_*.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            logger.warning("paper order load failed %s: %s", f.name, exc)
    return out


def save_order(data_dir: Path, order: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _orders_dir(data_dir, account_id) / f"{order['id']}.json"
    atomic_write_text(p, json.dumps(order, ensure_ascii=False, indent=2))


def get_order(data_dir: Path, order_id: str, account_id: str = DEFAULT_ACCOUNT_ID) -> Optional[dict]:
    p = _orders_dir(data_dir, account_id) / f"{order_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def create_order(
    data_dir: Path,
    symbol: str,
    side: str,
    *,
    account_id: str = DEFAULT_ACCOUNT_ID,
    qty: Optional[int] = None,
    amount: Optional[float] = None,
    order_type: str = "market",
    asset_type: Optional[str] = None,
    ref_price: Optional[float] = None,
    source: str = "manual",
) -> Tuple[Optional[dict], Optional[str]]:
    """创建订单并校验。qty 与 amount 二选一（amount 按参考价折算百股）。"""
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            raise ValueError("尚未创建模拟账户")
        if acc.get("status") != "active":
            return None, "账户已冻结，拒绝新订单"
        if side not in ("buy", "sell"):
            return None, f"side 非法: {side!r}"
        if order_type not in ("market", "next_open", "close"):
            return None, f"order_type 非法: {order_type!r}"
        symbol = (symbol or "").strip()
        if not symbol:
            return None, "symbol 不能为空"
        symbol = normalize_symbol(symbol)
        if asset_type is None:
            asset_type = guess_asset_type(symbol)

        # ETF 即时单 → 次日开盘（盘中钩子只喂股票快照）
        if order_type == "market" and asset_type == "etf":
            order_type = "next_open"

        if qty is None and amount is None:
            return None, "qty 与 amount 必须提供一个"
        if qty is None:
            if ref_price is None or ref_price <= 0:
                return None, "amount 模式需要参考价 ref_price"
            qty = qty_from_amount(float(amount), ref_price)
            if qty <= 0:
                return None, f"金额不足以买一手（参考价 {ref_price}）"
        qty = int(qty)
        if qty <= 0 or qty % LOT_SIZE != 0:
            return None, f"数量必须是 {LOT_SIZE} 的整数倍"

        acc_cash = float(acc["cash"])
        if side == "buy":
            est_price = float(ref_price) if ref_price else 0.0
            if (
                est_price > 0
                and qty * est_price * (1 + acc["slippage_bps"] / 10000)
                + buy_fee(qty, est_price, acc["commission_pct"])
                > acc_cash
            ):
                return None, f"可用资金不足（需约 {qty * est_price:.0f}，可用 {acc_cash:.0f}）"
        else:
            held = sell_capacity(data_dir, symbol, account_id)
            if held is None:
                return None, f"无 {symbol} 持仓，不能卖出"
            available, pending_sell = held
            if qty > available:
                return None, f"可卖数量不足（T+1）: 可卖 {available}，请求数量 {qty}"
            if pending_sell + qty > available:
                return None, (
                    f"可卖数量不足（T+1）: 可卖 {available}，已有待成交卖出 {pending_sell}，请求数量 {qty}"
                )

        positions = load_positions(data_dir, account_id)
        if (
            side == "buy"
            and symbol not in positions
            and len([p for p in positions.values() if p["qty"] > 0]) >= MAX_POSITION_SYMBOLS
        ):
            return None, f"持仓标的数已达上限 {MAX_POSITION_SYMBOLS}，不能再开新仓"

        order = {
            "id": _new_id("order"),
            "symbol": symbol,
            "asset_type": asset_type,
            "side": side,
            "qty": qty,
            "order_type": order_type,
            "status": "pending",
            "ref_price": float(ref_price) if ref_price else None,
            "postponed": 0,
            "source": source,
            "created_at": _now_iso(),
            "filled_at": None,
            "fill_price": None,
            "fees": None,
            "reason": None,
        }
        save_order(data_dir, order, account_id)
        return order, None


def cancel_order(data_dir: Path, order_id: str, account_id: str = DEFAULT_ACCOUNT_ID) -> Tuple[Optional[dict], Optional[str]]:
    with PAPER_LOCK:
        order = get_order(data_dir, order_id, account_id)
        if order is None:
            return None, f"订单不存在: {order_id}"
        if order["status"] != "pending":
            return None, f"订单状态为 {order['status']}，不可撤销"
        order["status"] = "cancelled"
        order["reason"] = "manual cancel"
        save_order(data_dir, order, account_id)
        return order, None


# ── 成交台账与持仓 ──────────────────────────────────────
def _fills_path(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    return _root(data_dir, account_id) / "fills.jsonl"


def load_fills(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> List[dict]:
    p = _fills_path(data_dir, account_id)
    if not p.exists():
        return []
    out: List[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception as exc:  # noqa: BLE001
            logger.warning("paper fill line skipped: %s", exc)
    return out


def load_positions(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Dict[str, dict]:
    p = _root(data_dir, account_id) / "positions.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data.get("positions", {})
        except Exception as exc:  # noqa: BLE001
            logger.warning("paper positions load failed, rebuilding: %s", exc)
    return replay_positions(data_dir, account_id=account_id)[0]


def replay_positions(
    data_dir: Path,
    fills: Optional[List[dict]] = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> Tuple[Dict[str, dict], float]:
    """由台账重放推导（持仓, 现金）——重建与校验的唯一权威实现。"""
    acc = get_account(data_dir, account_id)
    cash = float(acc["initial_cash"]) if acc else 0.0
    positions: Dict[str, dict] = {}
    for f in fills if fills is not None else load_fills(data_dir, account_id):
        kind = f.get("kind", "fill")
        symbol = f["symbol"]
        if kind == "corp_action":
            pos = positions.get(symbol)
            if pos is None:
                continue
            factor = float(f["factor"])
            for lot in pos["lots"]:
                lot["qty"] = round(lot["qty"] * factor, 6)
            pos["qty"] = round(pos["qty"] * factor, 6)
            pos["avg_cost"] = round(pos["avg_cost"] / factor, 6) if factor else 0.0
            pos["available_qty"] = round(sum(lot["qty"] for lot in pos["lots"]), 6)
            continue
        side, qty, price, fee = f["side"], int(f["qty"]), float(f["price"]), float(f.get("fee", 0))
        if side == "buy":
            cash -= qty * price + fee
            pos = positions.setdefault(
                symbol,
                {"asset_type": f.get("asset_type", "stock"), "qty": 0, "avg_cost": 0.0, "available_qty": 0, "lots": []},
            )
            total_cost = pos["avg_cost"] * pos["qty"] + qty * price + fee
            pos["qty"] += qty
            pos["avg_cost"] = round(total_cost / pos["qty"], 6) if pos["qty"] else 0.0
            pos["lots"].append({"date": f.get("date", ""), "qty": qty})
        else:
            cash += qty * price - fee
            pos = positions.get(symbol)
            if pos is None:
                logger.warning("replay: sell without position %s（台账异常）", symbol)
                pos = positions.setdefault(
                    symbol,
                    {"asset_type": f.get("asset_type", "stock"), "qty": 0, "avg_cost": 0.0, "available_qty": 0, "lots": []},
                )
            remain = qty
            for lot in pos["lots"]:
                if remain <= 0:
                    break
                take = min(lot["qty"], remain)
                lot["qty"] -= take
                remain -= take
            pos["lots"] = [lot for lot in pos["lots"] if lot["qty"] > 1e-9]
            pos["qty"] = max(0, pos["qty"] - qty)
            if pos["qty"] == 0:
                pos["avg_cost"] = 0.0
        pos["available_qty"] = _available_of(pos)
    return positions, round(cash, 2)


def sell_capacity(
    data_dir: Path, symbol: str, account_id: str = DEFAULT_ACCOUNT_ID
) -> Optional[Tuple[int, int]]:
    """（T+1 可卖数量, 同 symbol 已挂 pending 卖出合计）；无持仓返回 None。"""
    pos = load_positions(data_dir, account_id).get(normalize_symbol(symbol))
    if pos is None or pos["qty"] <= 0:
        return None
    available = _available_of(pos, cn_today().isoformat())
    pending_sell = sum(
        int(o["qty"])
        for o in load_orders(data_dir, account_id)
        if o["status"] == "pending" and o["side"] == "sell" and o["symbol"] == normalize_symbol(symbol)
    )
    return available, pending_sell


def _available_of(pos: dict, today: Optional[str] = None) -> int:
    if today is None:
        return int(sum(lot["qty"] for lot in pos["lots"]))
    return int(sum(lot["qty"] for lot in pos["lots"] if lot["date"] < today))


def _append_fill(data_dir: Path, fill: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _fills_path(data_dir, account_id)
    with PAPER_LOCK, p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(fill, ensure_ascii=False) + "\n")


def _materialize(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    positions, _cash = replay_positions(data_dir, account_id=account_id)
    acc = get_account(data_dir, account_id)
    if acc is not None:
        today = cn_today().isoformat()
        for pos in positions.values():
            pos["available_qty"] = _available_of(pos, today)
    atomic_write_text(
        _root(data_dir, account_id) / "positions.json",
        json.dumps({"updated_at": _now_iso(), "positions": positions}, ensure_ascii=False, indent=2),
    )


def rebuild_positions(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Dict[str, dict]:
    with PAPER_LOCK:
        positions, cash = replay_positions(data_dir, account_id=account_id)
        acc = get_account(data_dir, account_id)
        if acc is not None:
            acc["cash"] = cash
            save_account(data_dir, acc, account_id)
        today = cn_today().isoformat()
        for pos in positions.values():
            pos["available_qty"] = _available_of(pos, today)
        atomic_write_text(
            _root(data_dir, account_id) / "positions.json",
            json.dumps({"updated_at": _now_iso(), "positions": positions}, ensure_ascii=False, indent=2),
        )
        return positions


# ── 撮合 ────────────────────────────────────────────────
def _fill_order(
    data_dir: Path, order: dict, raw_price: float, day: str, account_id: str = DEFAULT_ACCOUNT_ID
) -> Optional[dict]:
    acc = get_account(data_dir, account_id)
    symbol, side, qty = order["symbol"], order["side"], int(order["qty"])
    asset_type = order.get("asset_type", "stock")
    price = apply_slippage(raw_price, side, float(acc["slippage_bps"]))

    prev = PREV_CLOSE_LOOKUP(symbol, asset_type, _date.fromisoformat(day))
    if prev is not None:
        up, down = limit_prices(prev, symbol, asset_type)
        if side == "buy" and price >= up:
            _queue_or_expire(data_dir, order, acc, f"触及涨停 {up} 买不进（模拟）", account_id)
            return None
        if side == "sell" and price <= down:
            _queue_or_expire(data_dir, order, acc, f"触及跌停 {down} 卖不出（模拟）", account_id)
            return None

    fee = (
        buy_fee(qty, price, acc["commission_pct"])
        if side == "buy"
        else sell_fee(qty, price, acc["commission_pct"], acc["stamp_tax_pct"])
    )
    gross = qty * price
    if side == "buy":
        if gross + fee > float(acc["cash"]) + 1e-6:
            _expire(data_dir, order, f"资金不足（需 {gross + fee:.2f}，可用 {acc['cash']:.2f}）", account_id)
            return None
        earlier_cash = sum(
            int(o["qty"]) * float(o["ref_price"] or 0)
            for o in load_orders(data_dir, account_id)
            if o["status"] == "pending"
            and o["side"] == "buy"
            and o["id"] != order["id"]
            and _order_sort_key(o) < _order_sort_key(order)
        )
        if earlier_cash and gross + fee + earlier_cash > float(acc["cash"]) + 1e-6:
            _expire(
                data_dir,
                order,
                f"资金被更早的待成交买入单占用（约 {earlier_cash:.0f}，可用 {acc['cash']:.0f}）",
                account_id,
            )
            return None
    if side == "sell":
        pos = load_positions(data_dir, account_id).get(symbol)
        avail = _available_of(pos, day) if pos else 0
        if pos is None or pos["qty"] < qty or avail < qty:
            _expire(data_dir, order, f"可卖数量不足（T+1）: 可卖 {avail}", account_id)
            return None
        pending_sell = sum(
            int(o["qty"])
            for o in load_orders(data_dir, account_id)
            if o["status"] == "pending"
            and o["side"] == "sell"
            and o["symbol"] == symbol
            and o["id"] != order["id"]
            and _order_sort_key(o) < _order_sort_key(order)
        )
        if pending_sell + qty > avail:
            _expire(
                data_dir,
                order,
                f"可卖数量被更早的待成交卖出单占用: 可卖 {avail}，先到 {pending_sell}",
                account_id,
            )
            return None

    fill = {
        "seq": int(datetime.now().timestamp() * 1000),
        "ts": _now_iso(),
        "date": day,
        "order_id": order["id"],
        "symbol": symbol,
        "asset_type": asset_type,
        "side": side,
        "qty": qty,
        "price": price,
        "fee": fee,
        "kind": "fill",
    }
    _append_fill(data_dir, fill, account_id)

    order["status"] = "filled"
    order["filled_at"] = fill["ts"]
    order["fill_price"] = price
    order["fees"] = fee
    save_order(data_dir, order, account_id)

    _cash = replay_positions(data_dir, account_id=account_id)[1]
    acc["cash"] = _cash
    save_account(data_dir, acc, account_id)
    _materialize(data_dir, account_id)

    try:
        from src.paper import paper_alerts

        paper_alerts.record_fill(data_dir, account_id, acc_name=acc.get("name") or account_id, fill=fill)
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper 成交事件落盘失败（不影响账务）: %s", exc)

    logger.info("paper filled: %s %s %d x %.3f fee %.2f", side, symbol, qty, price, fee)
    return fill


def _expire(data_dir: Path, order: dict, reason: str, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    order["status"] = "expired"
    order["reason"] = reason
    save_order(data_dir, order, account_id)


def _queue_or_expire(
    data_dir: Path, order: dict, acc: dict, reason: str, account_id: str = DEFAULT_ACCOUNT_ID
) -> None:
    postponed = int(order.get("postponed", 0))
    if acc.get("queue_limit_orders"):
        if postponed < MAX_POSTPONE_DAYS:
            order["order_type"] = "next_open"
            order["postponed"] = postponed + 1
            order["reason"] = f"{reason}；排队次日重试（{postponed + 1}/{MAX_POSTPONE_DAYS}）"
            order["queued_at"] = _now_iso()
            save_order(data_dir, order, account_id)
            return
        reason = f"{reason}；排队 {MAX_POSTPONE_DAYS} 日未成交，过期"
    _expire(data_dir, order, reason, account_id)


def day_fill_events(data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID) -> List[dict]:
    return [
        _fill_event(f, account_id)
        for f in load_fills(data_dir, account_id)
        if f.get("date") == day and f.get("kind") == "fill"
    ]


def _fill_event(fill: dict, account_id: str) -> dict:
    side_label = "买入" if fill["side"] == "buy" else "卖出"
    return {
        "source": "paper",
        "type": "fill",
        "severity": "info",
        "ts": int(fill["seq"]),
        "symbol": fill["symbol"],
        "side": fill["side"],
        "qty": fill["qty"],
        "price": fill["price"],
        "account_id": account_id,
        "message": f"模拟盘{side_label}成交 {fill['qty']}股 @ {fill['price']:.2f}",
    }


def evaluate_intraday(
    data_dir: Path, snapshot: Dict[str, float], account_id: str = DEFAULT_ACCOUNT_ID
) -> List[dict]:
    """盘中钩子：用最新快照价撮合 pending 即时单，返回本次成交事件。"""
    events: List[dict] = []
    with PAPER_LOCK:
        today = cn_today().isoformat()
        pending_orders = sorted(
            (o for o in load_orders(data_dir, account_id) if o["status"] == "pending" and o["order_type"] == "market"),
            key=_order_sort_key,
        )
        for order in pending_orders:
            price = snapshot.get(order["symbol"])
            if price is None or price <= 0:
                continue
            fill = _fill_order(data_dir, order, float(price), today, account_id)
            if fill is not None:
                events.append(_fill_event(fill, account_id))
    return events


# ── 盘后结算 ────────────────────────────────────────────
def _placed_after_price_time(order: dict, day: str) -> bool:
    stamp = order.get("queued_at") or order.get("created_at")
    try:
        ts = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return False
    if ts.tzinfo is not None:
        ts = ts.astimezone(CN_TZ)
    if ts.date().isoformat() != day:
        return False
    price_time = _SESSION_OPEN if order.get("order_type") == "next_open" else _SESSION_CLOSE
    return ts.time() >= price_time


def settle_day(
    data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID, *, force: bool = False
) -> dict:
    """盘后管道阶段：撮合顺延单 → 除权调整 → 定版净值。幂等（同日重复调用直接跳过）。"""
    summary = {"filled": 0, "expired": 0, "corp_actions": 0, "nav": None, "account": account_id}
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            return summary
        marker = _root(data_dir, account_id) / "settle_state.json"
        if not force and marker.exists():
            try:
                state = json.loads(marker.read_text(encoding="utf-8"))
                if state.get("day") == day:
                    return {**summary, "already_settled": True, "nav": state.get("nav")}
            except Exception:  # noqa: BLE001
                pass
        pending_orders = sorted(
            (o for o in load_orders(data_dir, account_id) if o["status"] == "pending"),
            key=_order_sort_key,
        )
        for order in pending_orders:
            bar = BAR_LOOKUP(order["symbol"], order.get("asset_type", "stock"), _date.fromisoformat(day))
            if bar is None:
                order["postponed"] = int(order.get("postponed", 0)) + 1
                if order["postponed"] > MAX_POSTPONE_DAYS:
                    order["status"] = "expired"
                    order["reason"] = f"连续 {MAX_POSTPONE_DAYS} 个交易日无行情，自动过期"
                    save_order(data_dir, order, account_id)
                    summary["expired"] += 1
                else:
                    save_order(data_dir, order, account_id)
                continue
            if _placed_after_price_time(order, day):
                continue
            raw = bar["open"] if order["order_type"] == "next_open" else bar["close"]
            before = order["status"]
            if _fill_order(data_dir, order, raw, day, account_id) is not None:
                summary["filled"] += 1
            elif before == "pending" and order["status"] == "expired":
                summary["expired"] += 1

        positions = load_positions(data_dir, account_id)
        applied = {(f["symbol"], f["date"]) for f in load_fills(data_dir, account_id) if f.get("kind") == "corp_action"}
        for symbol, pos in positions.items():
            if pos["qty"] <= 0:
                continue
            factor = FACTOR_LOOKUP(symbol, pos.get("asset_type", "stock"), _date.fromisoformat(day))
            if factor is None or (symbol, day) in applied:
                continue
            _append_fill(
                data_dir,
                {
                    "seq": int(datetime.now().timestamp() * 1000),
                    "ts": _now_iso(),
                    "date": day,
                    "order_id": None,
                    "symbol": symbol,
                    "asset_type": pos.get("asset_type", "stock"),
                    "side": "corp_action",
                    "kind": "corp_action",
                    "factor": factor,
                    "qty_before": pos["qty"],
                    "cost_before": pos["avg_cost"],
                },
                account_id,
            )
            summary["corp_actions"] += 1
        if summary["corp_actions"]:
            _materialize(data_dir, account_id)

        nav = daily_nav(data_dir, day, account_id=account_id)
        if nav is not None:
            benchmark = INDEX_CLOSE_LOOKUP(_date.fromisoformat(day))
            if benchmark is not None:
                nav["benchmark_close"] = benchmark
            _write_nav_line(data_dir, day, nav, account_id)
            summary["nav"] = nav
        atomic_write_text(
            marker,
            json.dumps({"day": day, "settled_at": _now_iso(), "nav": summary.get("nav")}, ensure_ascii=False, indent=2),
        )
    return summary


# ── 净值与总览 ──────────────────────────────────────────
def latest_close_prices(data_dir: Path, symbols) -> Dict[str, float]:
    """批量读各标的最近一日 raw close（定版口径估值用）。"""
    pairs = list(symbols.items()) if isinstance(symbols, dict) else list(symbols)
    out: Dict[str, float] = {}
    if not pairs:
        return out
    try:
        from src.storage import DatabaseManager

        for sym, asset_type in pairs:
            if not sym:
                continue
            code = normalize_symbol(sym)
            rows = DatabaseManager().get_data_range(code, cn_today() - timedelta(days=20), cn_today())
            if not rows:
                alt = code + (".SH" if code.startswith(("6", "5", "9")) else ".SZ")
                rows = DatabaseManager().get_data_range(alt, cn_today() - timedelta(days=20), cn_today())
            picked = _pick_raw_row(rows, code, rows[-1].date) if rows else None
            if picked and picked["close"] > 0:
                out[sym] = float(picked["close"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper latest_close_prices failed: %s", exc)
    return out


def latest_prices_from_daily(data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for symbol, pos in load_positions(data_dir, account_id).items():
        if pos["qty"] <= 0:
            continue
        bar = BAR_LOOKUP(symbol, pos.get("asset_type", "stock"), _date.fromisoformat(day))
        if bar is not None:
            out[symbol] = bar["close"]
    return out


def daily_nav(
    data_dir: Path,
    day: str,
    price_map: Optional[Dict[str, float]] = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> Optional[dict]:
    acc = get_account(data_dir, account_id)
    if acc is None:
        return None
    positions = load_positions(data_dir, account_id)
    prices = price_map if price_map is not None else latest_prices_from_daily(data_dir, day, account_id)
    missing = [s for s, p in positions.items() if p["qty"] > 0 and s not in prices]
    if missing:
        logger.warning("paper nav %s: 缺行情按成本计: %s", day, missing)
    mv = 0.0
    for symbol, pos in positions.items():
        if pos["qty"] <= 0:
            continue
        mv += pos["qty"] * prices.get(symbol, pos["avg_cost"])
    return {"date": day, "cash": round(float(acc["cash"]), 2), "mv": round(mv, 2), "nav": round(float(acc["cash"]) + mv, 2)}


def _write_nav_line(data_dir: Path, day: str, nav: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _nav_dir(data_dir, account_id) / "daily.jsonl"
    lines: List[str] = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(line).get("date") != day:
                    lines.append(line)
            except Exception:  # noqa: BLE001
                continue
    lines.append(json.dumps(nav, ensure_ascii=False))
    lines.sort(key=lambda s: json.loads(s)["date"])
    atomic_write_text(p, "\n".join(lines) + "\n")


def load_nav(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> List[dict]:
    p = _nav_dir(data_dir, account_id) / "daily.jsonl"
    if not p.exists():
        return []
    out: List[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:  # noqa: BLE001
            continue
    return out


def overview(
    data_dir: Path,
    price_map: Optional[Dict[str, float]] = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    estimating: Optional[bool] = None,
) -> dict:
    acc = get_account(data_dir, account_id)
    if acc is None:
        return {"initialized": False}
    positions = load_positions(data_dir, account_id)
    today = cn_today().isoformat()
    holdings = []
    mv = 0.0
    for symbol, pos in sorted(positions.items()):
        if pos["qty"] <= 0:
            continue
        price = (price_map or {}).get(symbol)
        last = price if price is not None else pos["avg_cost"]
        mv += pos["qty"] * last
        holdings.append(
            {
                "symbol": symbol,
                "asset_type": pos.get("asset_type", "stock"),
                "qty": pos["qty"],
                "avg_cost": pos["avg_cost"],
                "last_price": round(last, 4),
                "market_value": round(pos["qty"] * last, 2),
                "pnl": round(pos["qty"] * (last - pos["avg_cost"]), 2),
                "pnl_pct": round((last / pos["avg_cost"] - 1) * 100, 2) if pos["avg_cost"] else 0.0,
                "available_qty": _available_of(pos, today),
            }
        )
    return {
        "initialized": True,
        "account_id": account_id,
        "account_name": acc.get("name", account_id),
        "status": acc["status"],
        "queue_limit_orders": bool(acc.get("queue_limit_orders")),
        "cash": round(float(acc["cash"]), 2),
        "market_value": round(mv, 2),
        "total": round(float(acc["cash"]) + mv, 2),
        "total_pnl": round(float(acc["cash"]) + mv - float(acc["initial_cash"]), 2),
        "initial_cash": float(acc["initial_cash"]),
        "estimating": (price_map is not None) if estimating is None else bool(estimating),
        "holdings": holdings,
    }


# ── 回合统计（FIFO）────────────────────────────────────
def round_trips(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> List[dict]:
    fills = [f for f in load_fills(data_dir, account_id) if f.get("kind", "fill") == "fill"]
    lots: Dict[str, List[dict]] = {}
    rounds: List[dict] = []
    for f in fills:
        symbol = f["symbol"]
        if f["side"] == "buy":
            lots.setdefault(symbol, []).append(
                {
                    "date": f["date"],
                    "qty": int(f["qty"]),
                    "cost": float(f["price"]) * int(f["qty"]) + float(f.get("fee", 0)),
                }
            )
            continue
        remain = int(f["qty"])
        proceeds_unit = float(f["price"]) - float(f.get("fee", 0)) / max(int(f["qty"]), 1)
        pool = lots.get(symbol, [])
        while remain > 0 and pool:
            lot = pool[0]
            take = min(lot["qty"], remain)
            cost_part = lot["cost"] * take / lot["qty"]
            pnl = proceeds_unit * take - cost_part
            rounds.append(
                {
                    "symbol": symbol,
                    "open_date": lot["date"],
                    "close_date": f["date"],
                    "qty": take,
                    "pnl": round(pnl, 2),
                    "pnl_pct": round(pnl / cost_part * 100, 2) if cost_part else 0.0,
                    "holding_days": _days_between(lot["date"], f["date"]),
                }
            )
            lot["qty"] -= take
            lot["cost"] -= cost_part
            if lot["qty"] <= 0:
                pool.pop(0)
            remain -= take
    return rounds


def max_drawdown(nav_values: List[float]) -> Optional[float]:
    peak: Optional[float] = None
    mdd: Optional[float] = None
    for v in nav_values:
        if v <= 0:
            continue
        peak = v if peak is None else max(peak, v)
        dd = (peak - v) / peak
        mdd = dd if mdd is None else max(mdd, dd)
    return mdd


def stats(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> dict:
    rounds = round_trips(data_dir, account_id)
    wins = [r for r in rounds if r["pnl"] > 0]
    losses = [r for r in rounds if r["pnl"] <= 0]
    avg_win = sum(r["pnl"] for r in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(r["pnl"] for r in losses) / len(losses)) if losses else 0.0
    mdd = max_drawdown([n["nav"] for n in load_nav(data_dir, account_id)])
    return {
        "rounds": len(rounds),
        "win_rate": round(len(wins) / len(rounds) * 100, 2) if rounds else 0.0,
        "profit_loss_ratio": round(avg_win / avg_loss, 2) if avg_loss else None,
        "avg_holding_days": round(sum(r["holding_days"] for r in rounds) / len(rounds), 1) if rounds else 0.0,
        "realized_pnl": round(sum(r["pnl"] for r in rounds), 2),
        "max_drawdown": round(mdd * 100, 2) if mdd is not None else None,
    }


def _days_between(d1: str, d2: str) -> int:
    try:
        return (_date.fromisoformat(d2) - _date.fromisoformat(d1)).days
    except Exception:  # noqa: BLE001
        return 0
