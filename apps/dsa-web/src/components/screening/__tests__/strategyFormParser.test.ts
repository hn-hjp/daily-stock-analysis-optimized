import { describe, expect, it } from 'vitest';
import { parseStrategyForm } from '../StrategyEditorDrawer';

const SAMPLE_YAML = `name: macd_swing_long
display_name: "波段做多·零上金叉动能增强"
description: "零轴上方 DIF 上穿 DEA（当日金叉），且当前 MACD 柱高于其 5 日均线"
version: "1.0"
category: momentum
tags: [swing, macd, golden_cross]
style:
  risk_profile: balanced

screening:
  enabled: true
  market_scope: [cn]
  hard_filters:
    exclude_st: true
    amount_min: 30000000
    price_min: 4
    price_max: 220
    require_macd_golden_cross: true
    require_dif_above_zero: true
    require_macd_hist_above_ma5: true
  factor_weights:
    momentum: 0.32
    activity: 0.22
    liquidity: 0.18
  max_output: 5
`;

describe('parseStrategyForm', () => {
  it('backfills scalar fields, numeric filters, MACD booleans and weights', () => {
    const parsed = parseStrategyForm(SAMPLE_YAML);

    expect(parsed.displayName).toBe('波段做多·零上金叉动能增强');
    expect(parsed.description).toBe('零轴上方 DIF 上穿 DEA（当日金叉），且当前 MACD 柱高于其 5 日均线');
    expect(parsed.category).toBe('momentum');
    expect(parsed.market).toBe('cn');
    expect(parsed.maxOutput).toBe('5');

    expect(parsed.filters.amountMin).toBe('30000000');
    expect(parsed.filters.priceMin).toBe('4');
    expect(parsed.filters.priceMax).toBe('220');

    expect(parsed.booleans.macdCross).toBe(true);
    expect(parsed.booleans.difAboveZero).toBe(true);
    expect(parsed.booleans.histAboveMa5).toBe(true);

    expect(parsed.weights.momentum).toBe('0.32');
    expect(parsed.weights.activity).toBe('0.22');
    expect(parsed.weights.liquidity).toBe('0.18');
  });

  it('backfills divergence booleans from a bearish-divergence strategy', () => {
    const parsed = parseStrategyForm(`
name: dif_bottom_divergence
category: reversal
screening:
  market_scope: [cn]
  hard_filters:
    require_price_new_low: true
    require_dif_not_new_low: true
    require_dif_below_zero: true
    require_macd_hist_below_ma5: true
  max_output: 5
`);

    expect(parsed.booleans.priceNewLow).toBe(true);
    expect(parsed.booleans.difNotNewLow).toBe(true);
    expect(parsed.booleans.difBelowZero).toBe(true);
    expect(parsed.booleans.histBelowMa5).toBe(true);
  });

  it('defaults booleans to false when a MACD condition is absent', () => {    const parsed = parseStrategyForm(`
name: plain
category: trend
screening:
  market_scope: [us]
  hard_filters:
    price_min: 10
  max_output: 8
`);

    expect(parsed.booleans.macdCross).toBeUndefined();
    expect(parsed.booleans.difAboveZero).toBeUndefined();
    expect(parsed.booleans.histAboveMa5).toBeUndefined();
    expect(parsed.market).toBe('us');
    expect(parsed.maxOutput).toBe('8');
    expect(parsed.filters.priceMin).toBe('10');
  });

  it('falls back to safe defaults on empty yaml', () => {
    const parsed = parseStrategyForm('');
    expect(parsed.category).toBe('value');
    expect(parsed.market).toBe('cn');
    expect(parsed.maxOutput).toBe('5');
    expect(parsed.filters).toEqual({});
    expect(parsed.booleans).toEqual({});
  });
});
