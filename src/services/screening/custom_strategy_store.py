# -*- coding: utf-8 -*-
# Derived from AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf.
# Licensed under Apache-2.0 and modified for daily_stock_analysis.
"""User-authored screening strategy store.

Custom strategies live in a separate data directory so the built-in YAMLs
shipped with the screening engine stay read-only. Every write goes through the
same read-only parser used by the loader (``validate_strategy_text``) before
anything is persisted; invalid definitions are never written to disk.

Security:
- Strategy names are restricted to ``[a-z0-9_]`` to prevent path traversal.
- Delete/write only resolve inside the custom directory; built-in files are
  never touched.
"""
from __future__ import annotations

import contextlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.services.screening.config import Config
from src.services.screening.strategy import (
    load_all_strategies,
    load_all_strategies_merged,
    validate_strategy_text,
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class StrategyStoreError(Exception):
    """Raised when a custom strategy cannot be stored/loaded."""

    def __init__(self, code: str, message: str, issues: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.issues = issues or []


@dataclass
class CustomStrategyEntry:
    name: str
    file: str
    yaml: str
    source: str = "custom"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "file": self.file,
            "yaml": self.yaml,
            "source": self.source,
        }


def _config() -> Config:
    return Config.from_env()


def custom_dir() -> Path:
    directory = _config().custom_strategies_dir
    if directory is None:
        directory = _config().data_dir / "custom_strategies"
    return directory


def builtin_dir() -> Path:
    return _config().strategies_dir


def validate_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not _NAME_RE.match(cleaned):
        raise StrategyStoreError(
            "invalid_strategy_name",
            "策略 ID 只能包含小写字母、数字和下划线，须以字母开头，长度 2–64。",
        )
    return cleaned


def _resolve_custom_path(name: str) -> Path:
    """Resolve ``name`` to a file inside the custom directory (no traversal)."""
    name = validate_name(name)
    root = custom_dir().resolve()
    candidate = (root / f"{name}.yaml").resolve()
    if root not in candidate.parents and candidate != root:
        raise StrategyStoreError("invalid_strategy_name", "非法策略路径。")
    return candidate


def is_builtin(name: str) -> bool:
    name = validate_name(name)
    builtin = load_all_strategies(builtin_dir())
    return name in builtin


def list_custom() -> list[CustomStrategyEntry]:
    root = custom_dir()
    entries: list[CustomStrategyEntry] = []
    if not root.is_dir():
        return entries
    for filepath in sorted(root.glob("*.yaml")):
        try:
            text = filepath.read_text(encoding="utf-8")
        except OSError:
            continue
        entries.append(CustomStrategyEntry(
            name=filepath.stem,
            file=filepath.name,
            yaml=text,
        ))
    return entries


def read(name: str) -> CustomStrategyEntry:
    path = _resolve_custom_path(name)
    if not path.is_file():
        raise StrategyStoreError("strategy_not_found", f"自定义策略 {name!r} 不存在。")
    return CustomStrategyEntry(
        name=path.stem,
        file=path.name,
        yaml=path.read_text(encoding="utf-8"),
    )


def _validate(yaml_text: str, *, exclude_name: str | None) -> dict[str, Any]:
    result = validate_strategy_text(yaml_text)
    issues = result.get("issues") or []
    errors = [issue for issue in issues if issue.get("severity") == "error"]
    if not result.get("ok") or errors:
        raise StrategyStoreError(
            "invalid_strategy_yaml",
            "策略 YAML 校验未通过，未保存。",
            issues,
        )
    parsed = result.get("strategy") or {}
    parsed_name = str(parsed.get("name") or "")
    if exclude_name is None and parsed_name in load_all_strategies_merged():
        if parsed_name in load_all_strategies(builtin_dir()):
            raise StrategyStoreError(
                "builtin_strategy_protected",
                f"{parsed_name!r} 是内置策略，不能被自定义策略覆盖。",
                issues,
            )
        raise StrategyStoreError(
            "duplicate_strategy_name",
            f"策略 ID {parsed_name!r} 已存在；如需修改请使用编辑入口。",
            issues,
        )
    if exclude_name is not None and parsed_name != exclude_name:
        raise StrategyStoreError(
            "strategy_name_mismatch",
            f"YAML 内策略名 {parsed_name!r} 与目标 ID {exclude_name!r} 不一致。",
            issues,
        )
    return result


def create(yaml_text: str) -> CustomStrategyEntry:
    """Validate and persist a new custom strategy. Refuses to overwrite built-ins."""
    result = _validate(yaml_text, exclude_name=None)
    parsed_name = str((result.get("strategy") or {}).get("name") or "")
    name = validate_name(parsed_name)
    if is_builtin(name):
        raise StrategyStoreError(
            "builtin_strategy_protected",
            f"{name!r} 是内置策略，不能被自定义策略覆盖。",
        )
    path = _resolve_custom_path(name)
    if path.exists():
        raise StrategyStoreError(
            "duplicate_strategy_name",
            f"自定义策略 {name!r} 已存在；如需修改请使用编辑入口。",
        )
    _atomic_write(path, yaml_text)
    return read(name)


def update(name: str, yaml_text: str) -> CustomStrategyEntry:
    """Validate and overwrite an existing custom strategy. Built-ins are rejected."""
    target = validate_name(name)
    if is_builtin(target):
        raise StrategyStoreError(
            "builtin_strategy_protected",
            f"{target!r} 是内置策略，不允许编辑。",
        )
    _validate(yaml_text, exclude_name=target)
    path = _resolve_custom_path(target)
    if not path.is_file():
        raise StrategyStoreError("strategy_not_found", f"自定义策略 {target!r} 不存在。")
    _atomic_write(path, yaml_text)
    return read(target)


def delete(name: str) -> None:
    target = validate_name(name)
    if is_builtin(target):
        raise StrategyStoreError(
            "builtin_strategy_protected",
            f"{target!r} 是内置策略，不允许删除。",
        )
    path = _resolve_custom_path(target)
    if not path.is_file():
        raise StrategyStoreError("strategy_not_found", f"自定义策略 {target!r} 不存在。")
    path.unlink()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.stem}.", suffix=".yaml", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        tmp_path.replace(path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
