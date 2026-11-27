# -*- coding: utf-8 -*-
"""Per-category config field definitions (split from config_registry)."""

from __future__ import annotations

from typing import Any, Dict

from .base import FIELDS as _base
from .ai_model import FIELDS as _ai_model
from .data_source import FIELDS as _data_source
from .notification import FIELDS as _notification
from .system import FIELDS as _system
from .agent import FIELDS as _agent
from .backtest import FIELDS as _backtest

FIELDS_BY_CATEGORY: Dict[str, Dict[str, Dict[str, Any]]] = {
    'base': _base,
    'ai_model': _ai_model,
    'data_source': _data_source,
    'notification': _notification,
    'system': _system,
    'agent': _agent,
    'backtest': _backtest,
}
