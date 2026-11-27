# -*- coding: utf-8 -*-
"""Guard against config schema drift (batch 4).

The registry is the single source of truth. These tests fail when a registered
key is no longer documented in ``.env.example`` or is no longer referenced by
any runtime module, which is the typical symptom of a half-done rename.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_config_drift import (  # noqa: E402
    collect_drift,
    validate_metadata,
)


@pytest.fixture(scope="module")
def drift():
    return collect_drift()


def test_no_undocumented_registry_keys(drift):
    assert not drift["undocumented"], (
        "registered config keys missing from .env.example: "
        f"{sorted(drift['undocumented'])}"
    )


def test_no_orphan_registry_keys(drift):
    assert not drift["unreferenced"], (
        "registered config keys not referenced anywhere in source: "
        f"{sorted(drift['unreferenced'])}"
    )


def test_env_example_has_no_duplicates(drift):
    assert not drift["duplicate_in_env_example"], (
        "duplicate keys in .env.example: "
        f"{sorted(drift['duplicate_in_env_example'])}"
    )


def test_registry_metadata_is_complete():
    assert validate_metadata() == []
