# -*- coding: utf-8 -*-
"""日志显示时区测试：固定 UTC+8，不触碰系统 TZ 与调度时点。"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from src.logging_config import (  # noqa: E402
    LOG_DATE_FORMAT,
    LOG_DISPLAY_TIMEZONE,
    LOG_FORMAT,
    RelativePathFormatter,
)


def _record(timestamp: float) -> logging.LogRecord:
    record = logging.LogRecord(
        name="test.tz",
        level=logging.INFO,
        pathname=str(APP_ROOT / "src" / "logging_config.py"),
        lineno=1,
        msg="probe",
        args=(),
        exc_info=None,
    )
    record.created = timestamp
    record.msecs = (timestamp - int(timestamp)) * 1000
    return record


def test_display_timezone_is_fixed_utc_plus_8() -> None:
    assert LOG_DISPLAY_TIMEZONE.utcoffset(None) == timedelta(hours=8)


def test_format_time_uses_beijing_wall_clock() -> None:
    # 2026-11-29 12:00:00 UTC == 2026-11-29 20:00:00 UTC+8
    ts = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    formatter = RelativePathFormatter(LOG_FORMAT, LOG_DATE_FORMAT, relative_to=APP_ROOT)
    assert formatter.formatTime(_record(ts), LOG_DATE_FORMAT) == "2026-11-29 20:00:00"


def test_format_time_without_datefmt_keeps_milliseconds() -> None:
    ts = datetime(2026, 11, 29, 12, 0, 0, 250000, tzinfo=timezone.utc).timestamp()
    formatter = RelativePathFormatter(LOG_FORMAT, None, relative_to=APP_ROOT)
    assert formatter.formatTime(_record(ts)) == "2026-11-29 20:00:00,250"


def test_full_record_asctime_is_localized() -> None:
    ts = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    formatter = RelativePathFormatter(LOG_FORMAT, LOG_DATE_FORMAT, relative_to=APP_ROOT)
    line = formatter.format(_record(ts))
    assert line.startswith("2026-11-29 20:00:00 | INFO")
    assert "logging_config.py:1" in line
