# -*- coding: utf-8 -*-
"""模拟盘事件出口（成交/fill 事件写入 paper/events.jsonl）。

对应原版的 ``window.events.publish('paper:fill')``：Web 侧没有进程内事件总线，
落盘成 jsonl 给前端轮询，同时供告警/审计链路旁路消费。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import List

from src.paper import domain as paper

logger = logging.getLogger(__name__)


def _events_path(data_dir: Path) -> Path:
    d = Path(data_dir) / "paper"
    d.mkdir(parents=True, exist_ok=True)
    return d / "events.jsonl"


def record_fill(data_dir: Path, account_id: str, *, acc_name: str, fill: dict) -> None:
    payload = {
        "ts": fill.get("ts"),
        "seq": fill.get("seq"),
        "event": "paper:fill",
        "account_id": account_id,
        "account_name": acc_name,
        "date": fill.get("date"),
        "symbol": fill.get("symbol"),
        "side": fill.get("side"),
        "qty": fill.get("qty"),
        "price": fill.get("price"),
        "fee": fill.get("fee"),
        "kind": fill.get("kind", "fill"),
    }
    p = _events_path(data_dir)
    with paper.PAPER_LOCK, p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _trim(p)


def _trim(path: Path, keep_lines: int = 5000) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) <= keep_lines:
            return
        paper.atomic_write_text(path, "\n".join(lines[-keep_lines:]) + "\n")
    except Exception as exc:  # noqa: BLE001
        logger.warning("paper events trim failed: %s", exc)


def load_events(data_dir: Path, limit: int = 50) -> List[dict]:
    p = _events_path(data_dir)
    if not p.exists():
        return []
    out: List[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:  # noqa: BLE001
            continue
    return out[-limit:]
