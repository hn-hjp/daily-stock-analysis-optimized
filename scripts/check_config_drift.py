# -*- coding: utf-8 -*-
"""Config schema drift checker (batch 4 guardrail).

The registry (``src.core.config_registry`` + ``src.core.config_schema``) is the
single source of truth for configuration metadata. This script cross-checks it
against the two places that historically drifted:

1. ``.env.example`` — every registered key must be documented there.
2. Source code — every registered key must still be referenced somewhere
   outside the registry itself (i.e. not an orphan field left behind after a
   rename).

Run manually::

    python scripts/check_config_drift.py

Exit code 0 means no drift. The same checks are enforced by
``tests/test_config_schema_drift.py`` so CI catches new drift immediately.
"""

from __future__ import annotations

import pathlib
import re
import sys
from typing import Dict, Set

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config_registry import (  # noqa: E402
    get_category_definitions,
    get_field_definition,
    get_registered_field_keys,
)

SOURCE_ROOTS = ("src", "api", "data_provider")
SOURCE_FILES = ("main.py",)
REGISTRY_SKIP_PREFIXES = (
    "src/core/config_registry.py",
    "src/core/config_schema/",
)
ENV_KEY_PATTERN = re.compile(r"\s*#?\s*([A-Za-z0-9_]+)=")
ACTIVE_ENV_KEY_PATTERN = re.compile(r"([A-Za-z0-9_]+)=")

# Keys intentionally registered for UI/history but no longer read at runtime.
# Keep this list empty; add an entry together with a short reason only if a
# field is deliberately kept for backward compatibility.
UNREFERENCED_ALLOWED: Set[str] = set()

# Keys intentionally shipped without a line in .env.example (e.g. deprecated).
UNDOCUMENTED_ALLOWED: Set[str] = set()


def env_example_keys() -> Set[str]:
    path = ROOT / ".env.example"
    keys: Set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ENV_KEY_PATTERN.match(line)
        if match:
            keys.add(match.group(1))
    return keys


def source_texts() -> Dict[str, str]:
    texts: Dict[str, str] = {}
    for root in SOURCE_ROOTS:
        for path in (ROOT / root).rglob("*.py"):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(REGISTRY_SKIP_PREFIXES) or ".bak" in rel:
                continue
            texts[rel] = path.read_text(encoding="utf-8", errors="ignore")
    for name in SOURCE_FILES:
        path = ROOT / name
        if path.exists():
            texts[name] = path.read_text(encoding="utf-8", errors="ignore")
    return texts


def referenced_keys(texts: Dict[str, str]) -> Set[str]:
    found: Set[str] = set()
    for content in texts.values():
        for match in re.finditer(r"\b([A-Z][A-Z0-9_]{2,})\b", content):
            found.add(match.group(1))
    return found


def collect_drift() -> Dict[str, Set[str]]:
    registry = set(get_registered_field_keys())
    documented = env_example_keys()
    referenced = referenced_keys(source_texts())
    return {
        "undocumented": registry - documented - UNDOCUMENTED_ALLOWED,
        "unreferenced": registry - referenced - UNREFERENCED_ALLOWED,
        "duplicate_in_env_example": _duplicate_env_keys(),
    }


def _duplicate_env_keys() -> Set[str]:
    """Detect keys assigned more than once *actively* (last one silently wins).

    Commented example variants (``# KEY=value``) are intentional and ignored.
    """
    path = ROOT / ".env.example"
    seen: Set[str] = set()
    duplicates: Set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ACTIVE_ENV_KEY_PATTERN.match(line)
        if not match:
            continue
        key = match.group(1)
        if key in seen:
            duplicates.add(key)
        seen.add(key)
    return duplicates


def validate_metadata() -> list[str]:
    problems: list[str] = []
    categories = {item["category"] for item in get_category_definitions()}
    for key in get_registered_field_keys():
        definition = get_field_definition(key)
        category = definition.get("category")
        if category not in categories:
            problems.append(f"{key}: unknown category {category!r}")
        for field in ("title", "data_type", "ui_control"):
            if not definition.get(field):
                problems.append(f"{key}: missing {field}")
    return problems


def main() -> int:
    drift = collect_drift()
    metadata_problems = validate_metadata()
    failed = False
    for name, values in drift.items():
        if values:
            failed = True
            print(f"[drift] {name}: {sorted(values)}")
    for problem in metadata_problems:
        failed = True
        print(f"[metadata] {problem}")
    if not failed:
        print("config schema OK: 0 drift")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
