"""Regression tests for the fastapi-guard exchange-suffix false positive."""

from __future__ import annotations

import re

from api.middlewares.security_guard import _relax_exchange_suffix_false_positive


def _sensitive_file_patterns() -> list[str]:
    from guard_core.handlers import _suspatterns_pattern_table as table

    return [
        pattern
        for pattern, _contexts, category in table._PATTERN_DEFINITIONS
        if category == "sensitive_file"
    ]


def test_exchange_suffix_no_longer_matches_source_file_rule():
    _relax_exchange_suffix_false_positive()
    patterns = _sensitive_file_patterns()

    # A-share symbols carry an exchange suffix that used to look like `.sh`.
    assert not any(
        re.search(pattern, "/api/v1/portfolio/positions/600519.SH/analysis", re.IGNORECASE)
        for pattern in patterns
    )
    assert not any(
        re.search(pattern, "/api/v1/portfolio/positions/000001.SZ/analysis", re.IGNORECASE)
        for pattern in patterns
    )


def test_other_sensitive_file_patterns_are_kept():
    _relax_exchange_suffix_false_positive()
    patterns = _sensitive_file_patterns()

    for probe in ("/api/v1/files/.env", "/static/app.sql", "/tmp/config.yaml", "/.git/config"):
        assert any(re.search(pattern, probe, re.IGNORECASE) for pattern in patterns), probe
