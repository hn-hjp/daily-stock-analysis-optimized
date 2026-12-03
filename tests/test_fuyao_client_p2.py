# -*- coding: utf-8 -*-
"""P2: fuyao REST protocol + DSA unit-contract tests (no real network)."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from data_provider import fuyao_client as fc  # noqa: E402
from data_provider.fuyao_fetcher import FuyaoFetcher  # noqa: E402
from src.core.price_adjustment import NONE  # noqa: E402


class _FakeResponse:
    def __init__(self, payload=None, status_code=200, headers=None):
        self._payload = payload
        self.status_code = status_code
        self.text = "{}" if payload is None else "json"
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeHTTP:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if not self._responses:
            raise AssertionError("no more fake responses")
        return self._responses.pop(0)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_http(monkeypatch):
    holder = {}

    def factory(**kwargs):
        assert kwargs["headers"]["X-api-key"] == "test-key"
        return holder["http"]

    monkeypatch.setattr(fc.httpx, "Client", factory)

    def install(*responses):
        holder["http"] = _FakeHTTP(responses)
        return holder["http"]

    return install


def _envelope(data, code=0, message="ok"):
    return _FakeResponse({"code": code, "message": message, "data": data})


def _bar(day, close=100.0, volume=10000.0):
    return {
        "date_ms": fc.ms_of_date(day),
        "open_price": close - 1.0,
        "high_price": close + 1.0,
        "low_price": close - 2.0,
        "close_price": close,
        "volume": volume,
        "turnover": close * volume,
    }


# ---- 代码与时间的口径 ----
def test_thscode_covers_sh_sz_bse_and_sh_b_share():
    assert fc.to_thscode("600519") == "600519.SH"
    assert fc.to_thscode("000001") == "000001.SZ"
    assert fc.to_thscode("300750") == "300750.SZ"
    assert fc.to_thscode("159272") == "159272.SZ"  # 深市 ETF
    assert fc.to_thscode("920748") == "920748.BJ"
    assert fc.to_thscode("430047") == "430047.BJ"
    assert fc.to_thscode("900901") == "900901.SH"  # 沪 B，不是北交所
    with pytest.raises(ValueError):
        fc.to_thscode("AAPL")


def test_shanghai_midnight_ms_roundtrip():
    day = date(2026, 11, 27)
    ms = fc.ms_of_date(day)
    assert fc.date_of_ms(ms) == day
    # 上海零点 = UTC 前一日 16:00
    assert ms % 86_400_000 == 16 * 3_600_000
    assert fc.date_of_ms(None) is None
    assert fc.date_of_ms("bad") is None
    assert fc.date_of_ms(True) is None


def test_key_is_required():
    with pytest.raises(fc.FuyaoError, match="FUYAO_API_KEY"):
        fc.FuyaoClient("")


# ---- 信封与错误分类 ----
def test_envelope_happy_path(fake_http):
    http = fake_http(
        _envelope({"timestamp": 123, "total": 1, "item": [{"thscode": "600519.SH"}]})
    )
    client = fc.FuyaoClient("test-key")
    rows, total, server_ts = client.snapshot_page(limit=1)
    assert len(rows) == 1 and total == 1 and server_ts == 123
    assert http.calls[-1][1]["limit"] == 1
    client.close()
    assert http.closed


def test_envelope_rejects_nonzero_code_missing_code_and_bad_http(fake_http):
    fake_http(
        _envelope({}, code=1002, message="unknown"),
        _FakeResponse({"data": {}}),
        _FakeResponse({"code": 0, "data": {}}, status_code=500),
        _FakeResponse(None),
    )
    client = fc.FuyaoClient("test-key")
    with pytest.raises(fc.FuyaoError) as err:
        client.snapshot_page()
    assert err.value.code == 1002
    with pytest.raises(fc.FuyaoError, match="信封无效"):
        client.snapshot_page()
    with pytest.raises(fc.FuyaoError, match="HTTP 500"):
        client.snapshot_page()
    with pytest.raises(fc.FuyaoError, match="不是 JSON"):
        client.snapshot_page()


def test_probe_reports_failure_without_raising(fake_http):
    fake_http(_envelope({}, code=4001, message="rate limited"))
    client = fc.FuyaoClient("test-key")
    ok, detail = client.probe()
    assert ok is False and "4001" in detail


# ---- 日线口径锁定 ----
def test_historical_kline_locks_adjust_none(fake_http):
    http = fake_http(_envelope({"interval": "1d", "adjust": "none", "item": [_bar(date(2026, 11, 27))]}))
    client = fc.FuyaoClient("test-key")
    rows = client.historical_kline("600519.SH", 1, 2)
    assert len(rows) == 1
    path, params = http.calls[-1]
    assert path == "/api/a-share/prices/historical"
    assert params["adjust"] == "none" and params["interval"] == "1d"
    # 前复权序列有逐日漂移，必须拒绝
    with pytest.raises(fc.FuyaoError, match="口径被拒绝"):
        client.historical_kline("600519.SH", 1, 2, adjust="forward")


def test_historical_batch_validates_basis_symbol_and_window(fake_http):
    day = date(2026, 11, 27)
    start, end = fc.ms_of_date(day), fc.ms_of_date(day)
    good = _envelope(
        {
            "interval": "1d",
            "adjust": "none",
            "item": [{"thscode": "600519.SH", "item": [_bar(day)]}],
        }
    )
    bad_basis = _envelope({"interval": "1d", "adjust": "forward", "item": []})
    unknown_symbol = _envelope(
        {"interval": "1d", "adjust": "none",
         "item": [{"thscode": "999999.SH", "item": []}]}
    )
    missing_field = _envelope(
        {"interval": "1d", "adjust": "none",
         "item": [{"thscode": "600519.SH", "item": [{"date_ms": start}]}]}
    )
    out_of_window = _envelope(
        {"interval": "1d", "adjust": "none",
         "item": [{"thscode": "600519.SH", "item": [{**_bar(day), "date_ms": end + 1}]}]}
    )
    fake_http(good, bad_basis, unknown_symbol, missing_field, out_of_window)
    client = fc.FuyaoClient("test-key")
    grouped = client.historical_kline_batch(["600519.SH"], start, end)
    assert "600519.SH" in grouped
    for expected in ("不复权日线口径", "未知、重复或无效分组", "缺少必要字段", "超出请求窗口"):
        with pytest.raises(fc.FuyaoError, match=expected):
            client.historical_kline_batch(["600519.SH"], start, end)
    with pytest.raises(fc.FuyaoError, match="最多10"):
        client.historical_kline_batch([f"{i:06d}.SH" for i in range(11)], start, end)


# ---- DSA 单位契约（勿照抄 TSP） ----
def test_fetcher_declares_none_and_keeps_dsa_units():
    fetcher = FuyaoFetcher()
    assert fetcher.declared_price_adjustment == NONE
    assert "adjust=none" in fetcher.declared_adjustment_basis
    assert fetcher.is_available() is False  # 无 Key 时不可用

    raw = pd.DataFrame(
        [
            _bar(date(2026, 11, 26), close=100.0, volume=10000.0),
            _bar(date(2026, 11, 27), close=101.0, volume=12000.0),
        ]
    )
    out = fetcher._normalize_data(raw, "600519.SH")
    # 扶摇 volume 为「股」，DSA 标准列也是「股」→ 不缩放
    assert out["volume"].iloc[0] == 10000.0
    # turnover 为「元」，DSA amount 也是「元」→ 不缩放
    assert out["amount"].iloc[1] == 101.0 * 12000.0
    # DSA pct_chg 是百分数（1.0 表示 +1%），不是 TSP 的小数制
    assert round(float(out["pct_chg"].iloc[1]), 6) == 1.0
    assert out["date"].iloc[0] == date(2026, 11, 26)
    # DSA 库里 code 存六位裸码，normalize_stock_code 会剥掉 .SH 后缀
    assert out["code"].iloc[0] == "600519"
