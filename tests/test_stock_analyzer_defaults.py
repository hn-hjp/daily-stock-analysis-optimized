# -*- coding: utf-8 -*-
"""P0-2 回归测试：缺失数据不得反向变成看多证据（A1/A2/A3）。

设计约束：
1) 数据完整时评分与结论必须与改动前完全一致（零破坏）。
2) 缺失维度显式标记、不计分、不允许产出买入类结论。
3) 断言尽量用枚举的「值字符串」或按值构造，便于与改动前代码做 A/B 对照
   （旧代码没有这些枚举成员，各用例会独立失败而不是整文件 import error）。
"""
import math
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from src import stock_analyzer as sa


UNKNOWN_VOLUME = "量能数据缺失"
UNKNOWN_INDICATOR = "指标未预热"
NEUTRAL_MACD = "中性区域"


def make_df(n, volume_mode="normal", tail_down=True):
    """确定性 OHLCV：稳定上行 + 末根微跌（便于复现缩量回调分支）。"""
    dates = pd.date_range("2026-01-01", periods=n, freq="B")
    prices = [10.0 + 0.02 * i for i in range(n)]
    if tail_down and n >= 2:
        prices[-1] = prices[-2] * 0.995
    vol = [1000000 + (i % 7) * 50000 for i in range(n)]
    if volume_mode == "nan":
        vol = [np.nan] * n
    elif volume_mode == "zero_last":
        vol[-1] = 0
    elif volume_mode == "zero_all":
        vol = [0] * n
    return pd.DataFrame(
        {
            "date": dates,
            "open": prices,
            "high": [p * 1.01 for p in prices],
            "low": [p * 0.99 for p in prices],
            "close": prices,
            "volume": vol,
        }
    )


def analyze(n=60, volume_mode="normal"):
    return sa.StockTrendAnalyzer().analyze(make_df(n, volume_mode), "TEST")


def flags(result):
    return getattr(result, "data_quality_flags", [])


# ---------------------------------------------------------------- 零破坏基线

def test_normal_60_bars_are_unchanged():
    """完整 60 根有效数据：61 分 / 买入 / 量能正常，与改动前基线逐字段一致。"""
    r = analyze(60)
    assert r.signal_score == 61
    assert r.buy_signal.value == "买入"
    assert r.volume_status.value == "量能正常"
    assert r.volume_trend == "量能正常"
    assert r.macd_status.value == "死叉"
    assert r.rsi_status.value == "超买"
    assert flags(r) == []
    assert "data_quality_flags" in r.to_dict()
    assert "数据质量" not in sa.StockTrendAnalyzer().format_analysis(r)


def test_normal_volume_ratio_still_computed():
    r = analyze(60)
    assert math.isclose(r.volume_ratio_5d, 1.0087719298245614, rel_tol=1e-9)


# ---------------------------------------------------------------- A1 量能缺失

@pytest.mark.parametrize("mode", ["nan", "zero_last", "zero_all"])
def test_a1_missing_volume_is_not_bullish(mode):
    r = analyze(60, mode)
    assert r.volume_status.value == UNKNOWN_VOLUME
    assert "volume_data_missing" in flags(r)
    assert "缩量回调，主力洗盘" not in r.signal_reasons
    assert "洗盘" not in r.volume_trend
    assert r.signal_score < 61
    assert r.buy_signal.value == "观望"


@pytest.mark.parametrize("mode", ["nan", "zero_last", "zero_all"])
def test_a1_missing_volume_is_flagged_as_risk(mode):
    r = analyze(60, mode)
    assert any("量能数据缺失" in s for s in r.risk_factors)


@pytest.mark.parametrize("mode", ["nan", "zero_last", "zero_all"])
def test_a1_ratio_contract_stays_float_for_downstream(mode):
    """analysis_tools.py 对 ratio 做 round(x, 2)，缺失时仍须是 float。"""
    r = analyze(60, mode)
    assert isinstance(r.volume_ratio_5d, float)
    assert r.volume_ratio_5d == 0.0
    assert round(r.volume_ratio_5d, 2) == 0.0
    assert isinstance(r.to_dict()["volume_ratio_5d"], float)


def test_a1_non_numeric_volume_is_tolerated():
    df = make_df(60)
    df["volume"] = df["volume"].astype(object)
    df.loc[df.index[-1], "volume"] = "N/A"
    r = sa.StockTrendAnalyzer().analyze(df, "TEST")
    assert r.volume_status.value == UNKNOWN_VOLUME
    assert "volume_data_missing" in flags(r)


# ---------------------------------------------------------------- A2 指标预热

def test_a2_20_bars_macd_rsi_not_warmed_up():
    r = analyze(20)
    assert r.macd_status.value == UNKNOWN_INDICATOR
    assert r.rsi_status.value == UNKNOWN_INDICATOR
    assert "macd_not_warmed_up" in flags(r)
    assert "rsi_not_warmed_up" in flags(r)
    assert "ma60_not_warmed_up" in flags(r)
    # 改动前 74 分（含未预热的 MACD 8 + RSI 5），改动后两者不计分
    assert r.signal_score == 61
    assert r.buy_signal.value == "观望"
    assert "数据不足" not in "".join(r.signal_reasons)


def test_a2_25_bars_only_macd_not_warmed_up():
    r = analyze(25)
    assert r.macd_status.value == UNKNOWN_INDICATOR
    assert r.rsi_status.value != UNKNOWN_INDICATOR
    assert "macd_not_warmed_up" in flags(r)
    assert "rsi_not_warmed_up" not in flags(r)
    assert r.buy_signal.value == "观望"


def test_a2_45_bars_ma60_flag_only_keeps_conclusion():
    """MA60 未预热只做标注，不参与评分、不改结论。"""
    r = analyze(45)
    assert flags(r) == ["ma60_not_warmed_up"]
    assert r.signal_score == 61
    assert r.buy_signal.value == "买入"


def test_a2_10_bars_early_return_has_no_optimistic_defaults():
    r = analyze(10)
    assert r.volume_status.value == UNKNOWN_VOLUME
    assert r.macd_status.value == UNKNOWN_INDICATOR
    assert r.rsi_status.value == UNKNOWN_INDICATOR
    assert "insufficient_bars" in flags(r)
    assert r.signal_score == 0
    assert r.buy_signal.value == "观望"
    d = r.to_dict()
    assert d["volume_status"] == UNKNOWN_VOLUME
    assert d["macd_status"] == UNKNOWN_INDICATOR
    assert d["rsi_status"] == UNKNOWN_INDICATOR


# ---------------------------------------------------------------- A3 MACD 中性

def _macd_neutral_df():
    n = 26
    df = pd.DataFrame(
        {"MACD_DIF": [0.15] * n, "MACD_DEA": [0.10] * n, "MACD_BAR": [0.10] * n}
    )
    df.loc[df.index[-1], "MACD_DIF"] = 0.12
    df.loc[df.index[-1], "MACD_DEA"] = -0.05
    df.loc[df.index[-1], "MACD_BAR"] = 0.34
    return df


def test_a3_macd_neutral_is_not_bullish():
    r = sa.TrendAnalysisResult(code="NEUTRAL")
    sa.StockTrendAnalyzer()._analyze_macd(_macd_neutral_df(), r)
    assert r.macd_status.value == NEUTRAL_MACD
    assert "中性" in r.macd_signal


@patch("src.stock_analyzer.get_config")
def test_a3_macd_neutral_scores_5_not_8(mock_get_config):
    """中性区按 5 分计，比误判为多头(8 分)低 3 分。"""
    mock_get_config.return_value = MagicMock(bias_threshold=5.0)
    neutral = sa.MACDStatus(NEUTRAL_MACD)
    bullish = sa.MACDStatus.BULLISH

    def score_with(status):
        r = sa.TrendAnalysisResult(
            code="TEST",
            trend_status=sa.TrendStatus.BULL,
            ma5=10.0, ma10=9.5, ma20=9.0, ma60=8.5,
            current_price=10.0,
            volume_status=sa.VolumeStatus.NORMAL,
            volume_ratio_5d=1.0,
            macd_status=status,
            rsi_status=sa.RSIStatus.NEUTRAL,
        )
        sa.StockTrendAnalyzer()._generate_signal(r)
        return r.signal_score

    assert score_with(bullish) - score_with(neutral) == 3


# ---------------------------------------------------------------- 标记透出与结论守卫

def test_flags_are_exposed_in_to_dict_and_text():
    r = analyze(60, "nan")
    assert r.to_dict()["data_quality_flags"] == ["volume_data_missing"]
    text = sa.StockTrendAnalyzer().format_analysis(r)
    assert "数据质量" in text
    assert "volume_data_missing" in text


@patch("src.stock_analyzer.get_config")
def test_unknown_dimension_blocks_buy_even_with_strong_inputs(mock_get_config):
    """即使趋势/乖离/支撑全满分，任一 UNKNOWN 维度也不得产出买入类结论。"""
    mock_get_config.return_value = MagicMock(bias_threshold=5.0)
    r = sa.TrendAnalysisResult(
        code="TEST",
        trend_status=sa.TrendStatus.STRONG_BULL,
        trend_strength=90.0,
        ma5=10.0, ma10=9.5, ma20=9.0, ma60=8.5,
        current_price=10.0,
        bias_ma5=-1.0,
        volume_status=sa.VolumeStatus(UNKNOWN_VOLUME),
        volume_ratio_5d=0.0,
        support_ma5=True,
        support_ma10=True,
        macd_status=sa.MACDStatus.GOLDEN_CROSS_ZERO,
        rsi_status=sa.RSIStatus.OVERSOLD,
    )
    sa.StockTrendAnalyzer()._generate_signal(r)
    assert r.buy_signal.value == "观望"
    assert any("量能数据缺失" in s for s in r.risk_factors)


def test_new_enum_members_exist():
    assert sa.VolumeStatus(UNKNOWN_VOLUME).value == UNKNOWN_VOLUME
    assert sa.MACDStatus(UNKNOWN_INDICATOR).value == UNKNOWN_INDICATOR
    assert sa.MACDStatus(NEUTRAL_MACD).value == NEUTRAL_MACD
    assert sa.RSIStatus(UNKNOWN_INDICATOR).value == UNKNOWN_INDICATOR
