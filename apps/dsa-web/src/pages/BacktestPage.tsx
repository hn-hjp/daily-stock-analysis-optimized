import type React from 'react';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Check, Minus, X } from 'lucide-react';
import { backtestApi } from '../api/backtest';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { ApiErrorAlert, Card, Badge, EmptyState, Pagination, StatusDot, Tooltip } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { formatUiText, type UiLanguage } from '../i18n/uiText';
import {
  BACKTEST_DIRECTION_EXPECTED_LABELS,
  BACKTEST_MOVEMENT_LABELS,
  BACKTEST_OUTCOME_LABELS,
  BACKTEST_PHASE_FILTER_OPTIONS,
  BACKTEST_PHASE_LABELS,
  BACKTEST_STATUS_LABELS,
  BACKTEST_TEXT,
} from '../locales/featureText';
import type {
  BacktestResultItem,
  BacktestRunResponse,
  PerformanceMetrics,
  BacktestPhaseFilter,
  PortfolioBacktestResult,
} from '../types/backtest';
import { buildDecisionActionLabelMap, getDecisionActionLabel } from '../utils/decisionAction';
import { getMarketPhaseSummaryLabel } from '../utils/marketPhase';

const BACKTEST_INPUT_CLASS =
  'input-surface input-focus-glow h-11 w-full rounded-xl border bg-transparent px-4 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
const BACKTEST_COMPACT_INPUT_CLASS =
  'input-surface input-focus-glow h-10 rounded-xl border bg-transparent px-3 py-2 text-xs transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
type BacktestText = (typeof BACKTEST_TEXT)[UiLanguage];

interface AppliedBacktestFilters {
  code?: string;
  windowDays?: number;
  analysisDateFrom?: string;
  analysisDateTo?: string;
  phase: BacktestPhaseFilter;
}

// ============ Helpers ============

function pct(value?: number | null): string {
  if (value == null) return '--';
  return `${value.toFixed(1)}%`;
}

function phaseLabel(row: BacktestResultItem, language: UiLanguage): string {
  const label = getMarketPhaseSummaryLabel(row.marketPhaseSummary, language);
  if (label) {
    return label
      .replace('市场阶段: ', '')
      .replace('市场阶段：', '')
      .replace('Market phase: ', '');
  }
  return (row.marketPhase ? BACKTEST_PHASE_LABELS[language][row.marketPhase] : undefined) || row.marketPhase || '--';
}

function normalizeBacktestCode(value: string): string | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  return trimmed.toUpperCase();
}

function parseEvalWindowDays(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) {
    return undefined;
  }

  const parsed = parseInt(trimmed, 10);
  if (Number.isNaN(parsed) || parsed < 1) {
    return undefined;
  }

  return parsed;
}

function labelFromMap(value: string | null | undefined, labels: Record<string, string>): string {
  if (!value) return '--';
  return labels[value] ?? value;
}

function outcomeBadge(outcome: string | undefined, language: UiLanguage) {
  const labels = BACKTEST_OUTCOME_LABELS[language];
  if (!outcome) return <Badge variant="default">--</Badge>;
  switch (outcome) {
    case 'win':
      return <Badge variant="success" glow>{labels.win}</Badge>;
    case 'loss':
      return <Badge variant="danger" glow>{labels.loss}</Badge>;
    case 'neutral':
      return <Badge variant="warning">{labels.neutral}</Badge>;
    default:
      return <Badge variant="default">{outcome}</Badge>;
  }
}

function statusBadge(status: string, language: UiLanguage) {
  const labels = BACKTEST_STATUS_LABELS[language];
  switch (status) {
    case 'completed':
      return <Badge variant="success">{labels.completed}</Badge>;
    case 'insufficient':
    case 'insufficient_data':
      return <Badge variant="warning">{labels.insufficient}</Badge>;
    case 'error':
      return <Badge variant="danger">{labels.error}</Badge>;
    default:
      return <Badge variant="default">{status}</Badge>;
  }
}

function actualMovementBadge(movement: string | null | undefined, language: UiLanguage) {
  const labels = BACKTEST_MOVEMENT_LABELS[language];
  switch (movement) {
    case 'up':
      return <Badge variant="success">{labels.up}</Badge>;
    case 'down':
      return <Badge variant="danger">{labels.down}</Badge>;
    case 'flat':
      return <Badge variant="warning">{labels.flat}</Badge>;
    default:
      return <Badge variant="default">--</Badge>;
  }
}

function boolIcon(value: boolean | null | undefined, text: BacktestText) {
  if (value === true) {
    return (
      <span
        className="backtest-status-chip backtest-status-chip-success"
        aria-label={text.yes}
      >
        <StatusDot tone="success" className="backtest-status-chip-dot" />
        <Check className="h-3.5 w-3.5" />
      </span>
    );
  }

  if (value === false) {
    return (
      <span
        className="backtest-status-chip backtest-status-chip-danger"
        aria-label={text.no}
      >
        <StatusDot tone="danger" className="backtest-status-chip-dot" />
        <X className="h-3.5 w-3.5" />
      </span>
    );
  }

  return (
    <span
      className="backtest-status-chip backtest-status-chip-neutral"
      aria-label={text.unknown}
    >
      <StatusDot tone="neutral" className="backtest-status-chip-dot" />
      <Minus className="h-3.5 w-3.5" />
    </span>
  );
}

// ============ Metric Row ============

const MetricRow: React.FC<{ label: string; value: string; accent?: boolean }> = ({ label, value, accent }) => (
  <div className="backtest-metric-row">
    <span className="label">{label}</span>
    <span className={`value ${accent ? 'accent' : ''}`}>{value}</span>
  </div>
);

function phaseBreakdownText(metrics: PerformanceMetrics, language: UiLanguage): string | null {
  const breakdown = metrics.diagnostics?.phaseBreakdown;
  if (!breakdown || typeof breakdown !== 'object') return null;
  const item = breakdown as Record<string, unknown>;
  const phaseLabels = BACKTEST_PHASE_LABELS[language];
  const parts = [
    [phaseLabels.premarket, item.premarket],
    [phaseLabels.intraday, item.intraday],
    [phaseLabels.postmarket, item.postmarket],
    [phaseLabels.unknown, item.unknown],
  ]
    .map(([label, value]) => `${label} ${Number(value || 0)}`)
    .join(' / ');
  return parts;
}

// ============ Performance Card ============

const PerformanceCard: React.FC<{ metrics: PerformanceMetrics; title: string; language: UiLanguage }> = ({ metrics, title, language }) => {
  const text = BACKTEST_TEXT[language];
  const phaseText = phaseBreakdownText(metrics, language);
  return (
    <Card variant="gradient" padding="md" className="animate-fade-in">
      <div className="mb-3">
        <span className="label-uppercase">{title}</span>
      </div>
      <MetricRow label={text.directionAccuracy} value={pct(metrics.directionAccuracyPct)} accent />
      <MetricRow label={text.winRate} value={pct(metrics.winRatePct)} accent />
      <MetricRow label={text.avgSimulatedReturn} value={pct(metrics.avgSimulatedReturnPct)} />
      <MetricRow label={text.avgStockReturn} value={pct(metrics.avgStockReturnPct)} />
      <MetricRow label={text.stopLossTriggerRate} value={pct(metrics.stopLossTriggerRate)} />
      <MetricRow label={text.takeProfitTriggerRate} value={pct(metrics.takeProfitTriggerRate)} />
      <MetricRow label={text.avgDaysToFirstHit} value={metrics.avgDaysToFirstHit != null ? metrics.avgDaysToFirstHit.toFixed(1) : '--'} />
      <div className="backtest-metric-footer">
        <span className="text-xs text-muted-text">{text.evaluationCount}</span>
        <span className="text-xs text-secondary-text font-mono">
          {Number(metrics.completedCount)} / {Number(metrics.totalEvaluations)}
        </span>
      </div>
      <div className="flex items-center justify-between">
        <span className="text-xs text-muted-text">{text.outcomeSummary}</span>
        <span className="text-xs font-mono">
          <span className="text-success">{metrics.winCount}</span>
          {' / '}
          <span className="text-danger">{metrics.lossCount}</span>
          {' / '}
          <span className="text-warning">{metrics.neutralCount}</span>
        </span>
      </div>
      {phaseText ? (
        <div className="mt-3 border-t border-white/10 pt-2 text-xs text-muted-text">
          {formatUiText(text.phaseDistribution, { text: phaseText })}
        </div>
      ) : null}
      {metrics.sampleSizeSufficient === false ? (
        <div className="mt-3 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
          <div className="font-semibold">
            {language === 'zh' ? '样本不足，仅供参考' : 'Insufficient sample — indicative only'}
          </div>
          {(metrics.reliabilityNotes || []).map((note, index) => (
            <div key={index} className="mt-1 text-secondary-text">{note}</div>
          ))}
          {language === 'zh'
            ? '胜率、平均命中天数等退化指标不得作为主排名目标。'
            : 'Degenerate metrics (win rate, avg days to first hit) must not be primary ranking objectives.'}
        </div>
      ) : null}
    </Card>
  );
};

// ============ Run Summary ============

const RunSummary: React.FC<{
  data: BacktestRunResponse;
  language: UiLanguage;
  onExportEvidence?: (runId: string) => void;
  exportingEvidence?: boolean;
}> = ({ data, language, onExportEvidence, exportingEvidence }) => {
  const text = BACKTEST_TEXT[language];
  return (
  <div className="backtest-summary animate-fade-in">
    <span className="label">{text.processed} <span className="value">{data.processed}</span></span>
    <span className="label">{text.saved} <span className="value primary">{data.saved}</span></span>
    <span className="label">{text.completed} <span className="value success">{data.completed}</span></span>
    <span className="label">{text.insufficient} <span className="value warning">{data.insufficient}</span></span>
    {data.errors > 0 && (
      <span className="label">{text.errors} <span className="value danger">{data.errors}</span></span>
    )}
    {data.message && (
      <span className="label message">{data.message}</span>
    )}
    {data.runId && (
      <span className="label">
        {language === 'zh' ? '证据 ID' : 'Evidence ID'}{' '}
        <span className="value font-mono">{data.runId}</span>
        {onExportEvidence && (
          <button
            type="button"
            className="ml-2 rounded-lg border border-border bg-surface px-2 py-1 text-xs text-secondary-text transition-colors hover:text-cyan disabled:opacity-50"
            disabled={exportingEvidence}
            onClick={() => onExportEvidence(data.runId as string)}
          >
            {exportingEvidence
              ? (language === 'zh' ? '导出中...' : 'Exporting...')
              : (language === 'zh' ? '导出证据 JSON' : 'Export evidence JSON')}
          </button>
        )}
      </span>
    )}
    {data.evidenceSha256 && (
      <span className="label message font-mono">SHA-256: {data.evidenceSha256.slice(0, 16)}…</span>
    )}
    {data.lookaheadStatus && (
      <span className="label message">
        {language === 'zh' ? '前视审计' : 'Look-ahead'}: {data.lookaheadStatus}
        {Number(data.lookaheadDifferences || 0) > 0
          ? ` (${data.lookaheadDifferences})`
          : ''}
      </span>
    )}
  </div>
  );
};

// ============ B1: Executable Portfolio Backtest ============

const PortfolioBacktestCard: React.FC<{ language: UiLanguage }> = ({ language }) => {
  const today = new Date().toISOString().slice(0, 10);
  const yearAgo = new Date(Date.now() - 365 * 86400000).toISOString().slice(0, 10);
  const [code, setCode] = useState('000338');
  const [strategy, setStrategy] = useState('ma_trend');
  const [initialCash, setInitialCash] = useState('100000');
  const [fastMa, setFastMa] = useState('20');
  const [slowMa, setSlowMa] = useState('120');
  const [trendMa, setTrendMa] = useState('200');
  const [rsiPeriod, setRsiPeriod] = useState('14');
  const [rsiOversold, setRsiOversold] = useState('30');
  const [rsiOverbought, setRsiOverbought] = useState('70');
  const [costProfile, setCostProfile] = useState('cn_2023');
  const [stopLossPct, setStopLossPct] = useState('0');
  const [takeProfitPct, setTakeProfitPct] = useState('0');
  const [objective, setObjective] = useState('calmar_ratio');
  const [startDate, setStartDate] = useState(yearAgo);
  const [endDate, setEndDate] = useState(today);
  const [result, setResult] = useState<PortfolioBacktestResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [walkForward, setWalkForward] = useState<Record<string, unknown> | null>(null);
  const [guardian, setGuardian] = useState<Record<string, unknown> | null>(null);
  const [validationLoading, setValidationLoading] = useState(false);

  const buildConfig = () => {
    const config: Record<string, unknown> = {
      initial_cash: Number(initialCash) || 100000,
      cost_profile: costProfile,
      stop_loss_pct: Number(stopLossPct) || 0,
      take_profit_pct: Number(takeProfitPct) || 0,
    };
    if (strategy === 'ma_cross' || strategy === 'ma_trend') {
      config.fast = Number(fastMa) || 20;
      config.slow = Number(slowMa) || 120;
    }
    if (strategy === 'ma_trend') {
      config.trend = Number(trendMa) || 200;
    }
    if (strategy === 'rsi_reversion') {
      config.period = Number(rsiPeriod) || 14;
      config.oversold = Number(rsiOversold) || 30;
      config.overbought = Number(rsiOverbought) || 70;
    }
    return config;
  };

  const handleWalkForward = async () => {
    setValidationLoading(true);
    setError(null);
    try {
      setWalkForward(
        await backtestApi.runPortfolioWalkForward({
          code,
          startDate,
          endDate,
          strategy,
          config: buildConfig(),
          objective,
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setValidationLoading(false);
    }
  };

  const handleGuardian = async () => {
    setValidationLoading(true);
    setError(null);
    try {
      setGuardian(
        await backtestApi.verifyPortfolioGuardian({
          code,
          startDate,
          endDate,
          strategy,
          config: buildConfig(),
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setValidationLoading(false);
    }
  };

  const handleRun = async () => {
    setLoading(true);
    setError(null);
    try {
      const value = await backtestApi.runPortfolioBacktestFromDb({
        code,
        startDate,
        endDate,
        strategy,
        config: buildConfig(),
      });
      setResult(value);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const summary = result?.summary;
  const metricRows: [string, string][] = summary
    ? [
        [language === 'zh' ? '总收益' : 'Total return', `${Number(summary.totalReturnPct ?? 0).toFixed(2)}%`],
        [language === 'zh' ? '年化 CAGR' : 'CAGR', summary.cagrPct == null ? '--' : `${Number(summary.cagrPct).toFixed(2)}%`],
        ['Sharpe', summary.sharpeRatio == null ? '--' : Number(summary.sharpeRatio).toFixed(3)],
        ['Sortino', summary.sortinoRatio == null ? '--' : Number(summary.sortinoRatio).toFixed(3)],
        ['Calmar', summary.calmarRatio == null ? '--' : Number(summary.calmarRatio).toFixed(3)],
        [language === 'zh' ? '盈亏比' : 'Profit factor', summary.profitFactor == null ? '--' : Number(summary.profitFactor).toFixed(2)],
        [language === 'zh' ? '最大回撤' : 'Max drawdown', `${Number(summary.maxDrawdownPct ?? 0).toFixed(2)}%`],
        [language === 'zh' ? '期末权益' : 'Final equity', Number(summary.finalEquity ?? 0).toFixed(2)],
        [language === 'zh' ? '成交 / 被拒' : 'Fills / rejected', `${Number(summary.tradeCount ?? 0)} / ${Number(summary.rejectedOrderCount ?? 0)}`],
      ]
    : [];

  return (
    <section className="mt-4 rounded-2xl border border-border bg-card/95 p-4 shadow-soft-card">
      <div className="mb-1 flex items-center gap-2">
        <span className="label-uppercase">
          {language === 'zh' ? '可执行策略回测（独立引擎 · 只读）' : 'Executable strategy backtest (independent, read-only)'}
        </span>
        <Badge variant="info">B1</Badge>
      </div>
      <p className="mb-3 text-xs leading-5 text-muted-text">
        {language === 'zh'
          ? '与上方的「AI 建议事后评估」不同：这里按收盘决策、次日开盘撮合，强制 T+1、涨跌停不可成交、整手、费用与 FIFO 成本；读取本地单一口径日线，不写入任何账本。'
          : 'Unlike the AI-advice evaluation above, this simulates next-open fills with T+1, limit-up/down refusal, whole lots, fees and FIFO costs. Reads local single-adjustment bars; writes nothing.'}
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '股票代码' : 'Code'}
          <input value={code} onChange={(e) => setCode(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-32`} />
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '策略' : 'Strategy'}
          <select
            value={strategy}
            onChange={(e) => setStrategy(e.target.value)}
            className={`${BACKTEST_COMPACT_INPUT_CLASS} w-44`}
          >
            <option value="buy_and_hold">{language === 'zh' ? '买入持有（基准）' : 'Buy & hold (baseline)'}</option>
            <option value="ma_cross">{language === 'zh' ? 'MA20/120 金叉死叉' : 'MA20/120 cross'}</option>
            <option value="ma_trend">{language === 'zh' ? 'MA20/120 + 200 日趋势' : 'MA20/120 + 200d trend'}</option>
            <option value="rsi_reversion">{language === 'zh' ? 'RSI(14) 30/70 回归' : 'RSI(14) 30/70 reversion'}</option>
          </select>
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '初始资金' : 'Initial cash'}
          <input value={initialCash} onChange={(e) => setInitialCash(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-32`} />
        </label>
        {(strategy === 'ma_cross' || strategy === 'ma_trend') && (
          <>
            <label className="space-y-1 text-xs text-secondary-text">
              {language === 'zh' ? '快线' : 'Fast MA'}
              <input value={fastMa} onChange={(e) => setFastMa(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
            </label>
            <label className="space-y-1 text-xs text-secondary-text">
              {language === 'zh' ? '慢线' : 'Slow MA'}
              <input value={slowMa} onChange={(e) => setSlowMa(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
            </label>
          </>
        )}
        {strategy === 'ma_trend' && (
          <label className="space-y-1 text-xs text-secondary-text">
            {language === 'zh' ? '趋势线' : 'Trend MA'}
            <input value={trendMa} onChange={(e) => setTrendMa(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
          </label>
        )}
        {strategy === 'rsi_reversion' && (
          <>
            <label className="space-y-1 text-xs text-secondary-text">
              {language === 'zh' ? 'RSI 周期' : 'RSI period'}
              <input value={rsiPeriod} onChange={(e) => setRsiPeriod(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
            </label>
            <label className="space-y-1 text-xs text-secondary-text">
              {language === 'zh' ? '超卖' : 'Oversold'}
              <input value={rsiOversold} onChange={(e) => setRsiOversold(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
            </label>
            <label className="space-y-1 text-xs text-secondary-text">
              {language === 'zh' ? '超买' : 'Overbought'}
              <input value={rsiOverbought} onChange={(e) => setRsiOverbought(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
            </label>
          </>
        )}
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '费用档' : 'Costs'}
          <select value={costProfile} onChange={(e) => setCostProfile(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40`}>
            <option value="cn_2023">{language === 'zh' ? 'A股 2023 后' : 'CN 2023+'}</option>
            <option value="cn_conservative">{language === 'zh' ? 'A股保守' : 'CN conservative'}</option>
            <option value="zero">{language === 'zh' ? '零费用' : 'Zero fees'}</option>
          </select>
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '止损 %' : 'Stop loss %'}
          <input value={stopLossPct} onChange={(e) => setStopLossPct(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '止盈 %' : 'Take profit %'}
          <input value={takeProfitPct} onChange={(e) => setTakeProfitPct(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-20`} />
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? 'Walk-forward 目标' : 'Walk-forward objective'}
          <select value={objective} onChange={(e) => setObjective(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40`}>
            <option value="calmar_ratio">{language === 'zh' ? 'Calmar（推荐）' : 'Calmar (recommended)'}</option>
            <option value="sharpe_ratio">Sharpe</option>
            <option value="sortino_ratio">Sortino</option>
            <option value="cagr_pct">{language === 'zh' ? '年化收益' : 'CAGR'}</option>
            <option value="total_return_pct">{language === 'zh' ? '累计收益' : 'Total return'}</option>
            <option value="max_drawdown_pct">{language === 'zh' ? '最大回撤' : 'Max drawdown'}</option>
            <option value="profit_factor">{language === 'zh' ? '盈亏比' : 'Profit factor'}</option>
          </select>
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '开始' : 'From'}
          <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40`} />
        </label>
        <label className="space-y-1 text-xs text-secondary-text">
          {language === 'zh' ? '结束' : 'To'}
          <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40`} />
        </label>
        <button type="button" onClick={() => void handleRun()} disabled={loading} className="btn-primary h-10 px-4 text-xs">
          {loading ? (language === 'zh' ? '运行中...' : 'Running...') : (language === 'zh' ? '运行策略回测' : 'Run strategy backtest')}
        </button>
        <button type="button" onClick={() => void handleWalkForward()} disabled={validationLoading} className="btn-secondary h-10 px-4 text-xs">
          {language === 'zh' ? '滚动样本外验证' : 'Walk-forward'}
        </button>
        <button type="button" onClick={() => void handleGuardian()} disabled={validationLoading} className="btn-secondary h-10 px-4 text-xs">
          {language === 'zh' ? '守护复验' : 'Guardian verify'}
        </button>
      </div>

      {error && <div className="mt-3 text-xs text-danger">{error}</div>}

      {result && !result.able && (
        <div className="mt-3 rounded-xl border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
          {language === 'zh' ? '拒绝出结论：' : 'Refused to conclude: '}{result.unableReason}
          {language === 'zh'
            ? '（需要至少 2 根、且全部为同一明确复权口径的日线）'
            : ' (needs >= 2 bars with one explicit adjustment basis)'}
        </div>
      )}

      {result && result.able && summary && (
        <div className="mt-4 space-y-3">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 lg:grid-cols-6">
            {metricRows.map(([label, value]) => (
              <div key={label} className="rounded-xl border border-border bg-surface/55 px-3 py-2">
                <div className="text-xs text-muted-text">{label}</div>
                <div className="font-mono text-sm text-foreground">{value}</div>
              </div>
            ))}
          </div>

          {result.trades.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="backtest-table w-full text-xs">
                <thead>
                  <tr>
                    <th className="backtest-table-cell">{language === 'zh' ? '成交日' : 'Fill date'}</th>
                    <th className="backtest-table-cell">{language === 'zh' ? '方向' : 'Side'}</th>
                    <th className="backtest-table-cell">{language === 'zh' ? '数量' : 'Qty'}</th>
                    <th className="backtest-table-cell">{language === 'zh' ? '价格' : 'Price'}</th>
                    <th className="backtest-table-cell">{language === 'zh' ? '费用' : 'Fee'}</th>
                    <th className="backtest-table-cell">{language === 'zh' ? '税' : 'Tax'}</th>
                  </tr>
                </thead>
                <tbody>
                  {result.trades.slice(0, 8).map((trade) => (
                    <tr key={`${trade.tradeDate}-${trade.side}`}>
                      <td className="backtest-table-cell font-mono">{trade.tradeDate}</td>
                      <td className="backtest-table-cell">{trade.side}</td>
                      <td className="backtest-table-cell font-mono">{trade.quantity}</td>
                      <td className="backtest-table-cell font-mono">{trade.price.toFixed(2)}</td>
                      <td className="backtest-table-cell font-mono">{trade.fee.toFixed(2)}</td>
                      <td className="backtest-table-cell font-mono">{trade.tax.toFixed(2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="text-xs text-muted-text">{language === 'zh' ? '本策略在该窗口内没有成交。' : 'No fills in this window.'}</div>
          )}

          {result.rejectedOrders.length > 0 && (
            <div className="text-xs text-warning">
              {language === 'zh' ? '被拒订单：' : 'Rejected orders: '}
              {result.rejectedOrders.slice(0, 3).map((item) => `${item.tradeDate} ${item.reason}`).join(' / ')}
            </div>
          )}

          <details className="text-xs text-muted-text">
            <summary className="cursor-pointer">{language === 'zh' ? '模型局限（3 条）' : 'Model limitations (3)'}</summary>
            <ul className="mt-1 list-disc pl-5 leading-5">
              {result.limitations.map((item, index) => <li key={index}>{item}</li>)}
            </ul>
          </details>
        </div>
      )}

      {(walkForward || guardian) && (
        <details className="mt-3 text-xs text-muted-text" open>
          <summary className="cursor-pointer">
            {language === 'zh' ? '稳健性验证（滚动样本外 / 守护）' : 'Robustness checks (walk-forward / guardian)'}
          </summary>
          {walkForward && (
            <div className="mt-2 leading-5">
              {language === 'zh' ? '滚动样本外' : 'Walk-forward'}:{' '}
              {language === 'zh' ? '有效折' : 'folds'} {String(walkForward.nFolds ?? 0)} /{' '}
              {String(walkForward.nPlannedFolds ?? 0)},{' '}
              {language === 'zh' ? '跳过' : 'skipped'} {String(walkForward.nSkipped ?? 0)},{' '}
              {language === 'zh' ? 'OOS 复利' : 'OOS compounded'} {String(walkForward.compoundedOosReturnPct ?? 0)}%,{' '}
              {language === 'zh' ? '退化' : 'degradation'} {String(walkForward.degradation ?? '--')},{' '}
              {language === 'zh' ? '一致性' : 'consistency'} {String(walkForward.consistency ?? '--')}
            </div>
          )}
          {guardian && (
            <div className="mt-2 leading-5">
              {language === 'zh' ? '守护复验' : 'Guardian'}: {String(guardian.status ?? '--')}
              {guardian.alerts && Array.isArray(guardian.alerts) && guardian.alerts.length > 0
                ? ` — ${(guardian.alerts as string[]).join(' / ')}`
                : ''}
              {guardian.reason ? ` — ${String(guardian.reason)}` : ''}
            </div>
          )}
        </details>
      )}
    </section>
  );
};

// ============ Main Page ============

const BacktestPage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const text = BACKTEST_TEXT[language];
  const phaseFilterOptions = BACKTEST_PHASE_FILTER_OPTIONS[language];
  const actionLabels = buildDecisionActionLabelMap(t);

  // Set page title
  useEffect(() => {
    document.title = text.documentTitle;
  }, [text.documentTitle]);

  // A2: export the reproducibility evidence as a JSON file (read-only).
  const handleExportEvidence = async (runId: string) => {
    setExportingEvidence(true);
    setEvidenceExportError(null);
    try {
      const evidence = await backtestApi.getEvidence(runId);
      const blob = new Blob([JSON.stringify(evidence, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `backtest-evidence-${runId}.json`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      setEvidenceExportError(error instanceof Error ? error.message : String(error));
    } finally {
      setExportingEvidence(false);
    }
  };

  // Input state
  const [codeFilter, setCodeFilter] = useState('');
  const [analysisDateFrom, setAnalysisDateFrom] = useState('');
  const [analysisDateTo, setAnalysisDateTo] = useState('');
  const [phaseFilter, setPhaseFilter] = useState<BacktestPhaseFilter>('all');
  const [evalDays, setEvalDays] = useState('');
  const [forceRerun, setForceRerun] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [runResult, setRunResult] = useState<BacktestRunResponse | null>(null);
  const [exportingEvidence, setExportingEvidence] = useState(false);
  const [evidenceExportError, setEvidenceExportError] = useState<string | null>(null);
  const [runError, setRunError] = useState<ParsedApiError | null>(null);
  const [resultsRefreshError, setResultsRefreshError] = useState<ParsedApiError | null>(null);
  const [paginationError, setPaginationError] = useState<ParsedApiError | null>(null);
  const [perfError, setPerfError] = useState<ParsedApiError | null>(null);
  const pageError = paginationError ?? resultsRefreshError ?? perfError;

  // Results state
  const [results, setResults] = useState<BacktestResultItem[]>([]);
  const [totalResults, setTotalResults] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [isLoadingResults, setIsLoadingResults] = useState(false);
  const pageSize = 20;

  // Performance state
  const [overallPerf, setOverallPerf] = useState<PerformanceMetrics | null>(null);
  const [stockPerf, setStockPerf] = useState<PerformanceMetrics | null>(null);
  const [isLoadingPerf, setIsLoadingPerf] = useState(false);
  const [appliedFilters, setAppliedFilters] = useState<AppliedBacktestFilters>({ phase: 'all' });
  const mountedRef = useRef(true);
  const resultsRequestIdRef = useRef(0);
  const perfRequestIdRef = useRef(0);
  const evalDaysEditedRef = useRef(false);
  const effectiveWindowDays = appliedFilters.windowDays;
  const isNextDayValidation = effectiveWindowDays === 1;
  const showNextDayActualColumns = isNextDayValidation;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resultsRequestIdRef.current += 1;
      perfRequestIdRef.current += 1;
    };
  }, []);

  // Fetch results
  const fetchResults = useCallback(async (
    page = 1,
    code?: string,
    windowDays?: number,
    startDate?: string,
    endDate?: string,
    phase?: BacktestPhaseFilter,
    options?: { isPagination?: boolean },
  ) => {
    const requestId = ++resultsRequestIdRef.current;
    const isPagination = Boolean(options?.isPagination);
    setIsLoadingResults(true);
    try {
      const response = await backtestApi.getResults({
        code: code || undefined,
        evalWindowDays: windowDays,
        analysisDateFrom: startDate || undefined,
        analysisDateTo: endDate || undefined,
        analysisPhase: phase && phase !== 'all' ? phase : undefined,
        page,
        limit: pageSize,
      });
      if (!mountedRef.current || requestId !== resultsRequestIdRef.current) {
        return;
      }
      setResults(response.items);
      setTotalResults(response.total);
      setCurrentPage(response.page);
      setAppliedFilters({
        code,
        windowDays,
        analysisDateFrom: startDate || undefined,
        analysisDateTo: endDate || undefined,
        phase: phase ?? 'all',
      });
      if (isPagination) {
        setPaginationError(null);
      } else {
        setResultsRefreshError(null);
        setPaginationError(null);
      }
    } catch (err) {
      if (!mountedRef.current || requestId !== resultsRequestIdRef.current) {
        return;
      }
      console.error('Failed to fetch backtest results:', err);
      const parsedErr = getParsedApiError(err);
      if (isPagination) {
        setPaginationError(parsedErr);
      } else {
        setResultsRefreshError(parsedErr);
        setPaginationError(null);
      }
    } finally {
      if (mountedRef.current && requestId === resultsRequestIdRef.current) {
        setIsLoadingResults(false);
      }
    }
  }, []);

  // Fetch performance
  const fetchPerformance = useCallback((
    code?: string,
    windowDays?: number,
    startDate?: string,
    endDate?: string,
    phase?: BacktestPhaseFilter,
  ) => {
    const requestId = ++perfRequestIdRef.current;
    const params = {
      evalWindowDays: windowDays,
      analysisDateFrom: startDate || undefined,
      analysisDateTo: endDate || undefined,
      analysisPhase: phase && phase !== 'all' ? phase : undefined,
    };
    setIsLoadingPerf(true);
    let pending = code ? 2 : 1;
    let overallError: ParsedApiError | null = null;
    let stockError: ParsedApiError | null = null;
    if (!code) {
      setStockPerf(null);
    }

    const markSettled = () => {
      if (!mountedRef.current || requestId !== perfRequestIdRef.current) {
        return;
      }
      setPerfError(overallError ?? stockError);
      pending -= 1;
      if (pending === 0) {
        setIsLoadingPerf(false);
      }
    };

    void backtestApi.getOverallPerformance(params).then(
      (overallValue) => {
        if (!mountedRef.current || requestId !== perfRequestIdRef.current) {
          return;
        }
        setOverallPerf(overallValue);
        overallError = null;
        markSettled();
      },
      (reason) => {
        if (!mountedRef.current || requestId !== perfRequestIdRef.current) {
          return;
        }
        console.error('Failed to fetch overall performance:', reason);
        overallError = getParsedApiError(reason);
        markSettled();
      },
    );

    if (code) {
      void backtestApi.getStockPerformance(code, params).then(
        (stockValue) => {
          if (!mountedRef.current || requestId !== perfRequestIdRef.current) {
            return;
          }
          setStockPerf(stockValue);
          stockError = null;
          markSettled();
        },
        (reason) => {
          if (!mountedRef.current || requestId !== perfRequestIdRef.current) {
            return;
          }
          console.error('Failed to fetch stock performance:', reason);
          setStockPerf(null);
          stockError = getParsedApiError(reason);
          markSettled();
        },
      );
    }
  }, []);

  // Initial load — fetch performance first, then filter results by its window
  useEffect(() => {
    const initRequestId = ++perfRequestIdRef.current;
    const init = async () => {
      setIsLoadingPerf(true);
      let windowDays: number | undefined;
      try {
        // Get latest performance (unfiltered returns most recent summary)
        const overall = await backtestApi.getOverallPerformance();
        if (!mountedRef.current || initRequestId !== perfRequestIdRef.current) {
          return;
        }
        setOverallPerf(overall);
        setPerfError(null);
        // Use the summary's eval_window_days to filter results consistently
        windowDays = overall?.evalWindowDays;
        if (windowDays && !evalDaysEditedRef.current) {
          setEvalDays((current) => current || String(windowDays));
        }
      } catch (err) {
        if (!mountedRef.current || initRequestId !== perfRequestIdRef.current) {
          return;
        }
        console.error('Failed to fetch initial performance:', err);
        setPerfError(getParsedApiError(err));
      } finally {
        if (mountedRef.current && initRequestId === perfRequestIdRef.current) {
          setIsLoadingPerf(false);
        }
      }

      if (!mountedRef.current || initRequestId !== perfRequestIdRef.current) {
        return;
      }
      await fetchResults(1, undefined, windowDays, undefined, undefined, 'all');
    };
    void init();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Run backtest
  const handleRun = async () => {
    setIsRunning(true);
    setRunResult(null);
    setRunError(null);
    try {
      const code = normalizeBacktestCode(codeFilter);
      const requestedEvalWindowDays = parseEvalWindowDays(evalDays);
      const dateFrom = analysisDateFrom || undefined;
      const dateTo = analysisDateTo || undefined;
      const response = await backtestApi.run({
        code,
        force: forceRerun || undefined,
        minAgeDays: forceRerun ? 0 : undefined,
        evalWindowDays: requestedEvalWindowDays,
        analysisDateFrom: dateFrom,
        analysisDateTo: dateTo,
      });
      if (!mountedRef.current) {
        return;
      }
      setRunResult(response);
      const effectiveEvalWindowDays =
        response.appliedEvalWindowDays
        ?? requestedEvalWindowDays
        ?? parseEvalWindowDays(evalDays)
        ?? overallPerf?.evalWindowDays;
      if (effectiveEvalWindowDays != null) {
        evalDaysEditedRef.current = true;
        setEvalDays(String(effectiveEvalWindowDays));
      }
      // Refresh data with same eval_window_days; currentPage and appliedFilters commit when results resolve.
      void fetchResults(1, code, effectiveEvalWindowDays, dateFrom, dateTo, phaseFilter);
      void fetchPerformance(code, effectiveEvalWindowDays, dateFrom, dateTo, phaseFilter);
    } catch (err) {
      if (!mountedRef.current) {
        return;
      }
      setRunError(getParsedApiError(err));
    } finally {
      if (mountedRef.current) {
        setIsRunning(false);
      }
    }
  };

  // Filter by code
  const handleFilter = () => {
    const code = normalizeBacktestCode(codeFilter);
    const requestedWindowDays = parseEvalWindowDays(evalDays);
    const dateFrom = analysisDateFrom || undefined;
    const dateTo = analysisDateTo || undefined;
    const phase = phaseFilter;
    void fetchResults(1, code, requestedWindowDays, dateFrom, dateTo, phase);
    void fetchPerformance(code, requestedWindowDays, dateFrom, dateTo, phase);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      handleFilter();
    }
  };

  const handleShowNextDay = () => {
    const code = normalizeBacktestCode(codeFilter);
    const dateFrom = analysisDateFrom || undefined;
    const dateTo = analysisDateTo || undefined;
    evalDaysEditedRef.current = true;
    setEvalDays('1');
    void fetchResults(1, code, 1, dateFrom, dateTo, phaseFilter);
    void fetchPerformance(code, 1, dateFrom, dateTo, phaseFilter);
  };

  // Pagination
  const totalPages = Math.ceil(totalResults / pageSize);
  const handlePageChange = (page: number) => {
    const windowDays = appliedFilters.windowDays;
    void fetchResults(
      page,
      appliedFilters.code,
      windowDays,
      appliedFilters.analysisDateFrom,
      appliedFilters.analysisDateTo,
      appliedFilters.phase,
      { isPagination: true },
    );
  };

  return (
    <div className="min-h-full flex flex-col rounded-[1.5rem] bg-transparent">
      {/* Header */}
      <header className="flex-shrink-0 border-b border-white/5 px-3 py-3 sm:px-4">
        <div className="flex max-w-5xl flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-[1_1_220px]">
            <input
              type="text"
              value={codeFilter}
              onChange={(e) => setCodeFilter(e.target.value.toUpperCase())}
              onKeyDown={handleKeyDown}
              placeholder={text.codePlaceholder}
              disabled={isRunning}
              className={BACKTEST_INPUT_CLASS}
            />
          </div>
          <button
            type="button"
            onClick={handleFilter}
            disabled={isLoadingResults}
            className="btn-secondary flex items-center gap-1.5 whitespace-nowrap"
          >
            {text.filter}
          </button>
          <div className="flex items-center gap-2 whitespace-nowrap lg:w-40 lg:justify-between">
            <span className="text-xs text-muted-text">{text.evalWindow}</span>
            <input
              type="number"
              min={1}
              max={120}
              value={evalDays}
              onChange={(e) => {
                evalDaysEditedRef.current = true;
                setEvalDays(e.target.value);
              }}
              onKeyDown={handleKeyDown}
              placeholder="10"
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} w-24 text-center tabular-nums`}
            />
          </div>
          <div className="flex items-center gap-2 whitespace-nowrap">
            <span className="text-xs text-muted-text">{text.phase}</span>
            <select
              value={phaseFilter}
              onChange={(e) => setPhaseFilter(e.target.value as BacktestPhaseFilter)}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} w-28`}
            >
              {phaseFilterOptions.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </div>
          <div className="flex items-center gap-2 whitespace-nowrap">
            <span className="text-xs text-muted-text">{text.startDate}</span>
            <input
              type="date"
              aria-label={text.startDateAria}
              value={analysisDateFrom}
              onChange={(e) => setAnalysisDateFrom(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40 text-center tabular-nums`}
            />
          </div>
          <div className="flex items-center gap-2 whitespace-nowrap">
            <span className="text-xs text-muted-text">{text.endDate}</span>
            <input
              type="date"
              aria-label={text.endDateAria}
              value={analysisDateTo}
              onChange={(e) => setAnalysisDateTo(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} w-40 text-center tabular-nums`}
            />
          </div>
          <button
            type="button"
            onClick={handleShowNextDay}
            disabled={isLoadingResults || isLoadingPerf}
            className={`backtest-force-btn ${isNextDayValidation ? 'active' : ''}`}
          >
            <span className="dot" />
            {text.oneDayValidation}
          </button>
          <button
            type="button"
            onClick={() => setForceRerun(!forceRerun)}
            disabled={isRunning}
            className={`backtest-force-btn ${forceRerun ? 'active' : ''}`}
          >
            <span className="dot" />
            {text.forceRerun}
          </button>
          <button
            type="button"
            onClick={handleRun}
            disabled={isRunning}
            className="btn-primary flex items-center gap-1.5 whitespace-nowrap"
          >
            {isRunning ? (
              <>
                <svg className="w-3.5 h-3.5 animate-spin" fill="none" viewBox="0 0 24 24">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                </svg>
                {text.running}
              </>
            ) : (
              text.runBacktest
            )}
          </button>
        </div>
        {runResult && (
          <div className="mt-2 max-w-4xl">
            <RunSummary
              data={runResult}
              language={language}
              onExportEvidence={(runId) => void handleExportEvidence(runId)}
              exportingEvidence={exportingEvidence}
            />
            {evidenceExportError && (
              <div className="mt-2 text-xs text-danger">
                {language === 'zh' ? '证据导出失败：' : 'Evidence export failed: '}{evidenceExportError}
              </div>
            )}
          </div>
        )}
        {runError && (
          <ApiErrorAlert error={runError} className="mt-2 max-w-4xl" />
        )}
        <p className="mt-2 text-xs text-muted-text">
          {isNextDayValidation
            ? text.oneDayModeDescription
            : text.windowModeDescription}
        </p>
      </header>

      {/* Main content */}
      <main className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-3 lg:flex-row">
        {/* Left sidebar - Performance */}
        <div className="flex max-h-[38vh] flex-col gap-3 overflow-y-auto lg:max-h-none lg:w-60 lg:flex-shrink-0">
          {isLoadingPerf ? (
            <div className="flex items-center justify-center py-8">
              <div className="backtest-spinner sm" />
            </div>
          ) : overallPerf ? (
            <PerformanceCard metrics={overallPerf} title={text.overallPerformance} language={language} />
          ) : (
            <EmptyState
              title={text.noMetricsTitle}
              description={text.noMetricsDescription}
              className="h-full min-h-[12rem] border-dashed bg-card/45 shadow-none"
            />
          )}

          {stockPerf && (
            <PerformanceCard metrics={stockPerf} title={`${stockPerf.code || codeFilter}`} language={language} />
          )}
        </div>

        {/* Right content - Results table */}
        <section className="min-h-0 flex-1 overflow-y-auto">
          {pageError ? (
            <ApiErrorAlert error={pageError} className="mb-3" />
          ) : null}
          {isLoadingResults ? (
            <div className="flex flex-col items-center justify-center h-64">
              <div className="backtest-spinner md" />
              <p className="mt-3 text-secondary-text text-sm">{text.loadingResults}</p>
            </div>
          ) : results.length === 0 ? (
            <EmptyState
              title={text.noResultsTitle}
              description={text.noResultsDescription}
              className="backtest-empty-state border-dashed"
              icon={(
                <svg className="h-6 w-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
                </svg>
              )}
            />
          ) : (
            <div className="animate-fade-in">
              <div className="backtest-table-toolbar">
                <div className="backtest-table-toolbar-meta">
                  <span className="label-uppercase">{isNextDayValidation ? text.nextDayValidation : text.resultSet}</span>
                  <span className="text-xs text-secondary-text">
                    {appliedFilters.code ? formatUiText(text.filteredStock, { code: appliedFilters.code }) : text.allStocks}
                    {effectiveWindowDays ? ` · ${formatUiText(text.dayWindow, { days: effectiveWindowDays })}` : ''}
                    {appliedFilters.phase !== 'all' ? ` · ${phaseFilterOptions.find((item) => item.value === appliedFilters.phase)?.label ?? appliedFilters.phase}` : ''}
                    {appliedFilters.analysisDateFrom ? ` · ${formatUiText(text.fromDate, { date: appliedFilters.analysisDateFrom })}` : ''}
                    {appliedFilters.analysisDateTo ? ` · ${formatUiText(text.toDate, { date: appliedFilters.analysisDateTo })}` : ''}
                  </span>
                </div>
                <span className="backtest-table-scroll-hint">{text.scrollHint}</span>
              </div>
              <div className="backtest-table-wrapper">
                <table className="backtest-table min-w-[900px] w-full text-sm">
                  <thead className="backtest-table-head">
                    <tr className="text-left">
                      <th className="backtest-table-head-cell">{text.stock}</th>
                      <th className="backtest-table-head-cell">{text.analysisDate}</th>
                      <th className="backtest-table-head-cell">{text.phase}</th>
                      <th className="backtest-table-head-cell">{text.aiPrediction}</th>
                      <th className="backtest-table-head-cell">
                        {showNextDayActualColumns ? text.actualPerformance : text.windowReturn}
                      </th>
                      <th className="backtest-table-head-cell">
                        {showNextDayActualColumns ? text.accuracy : text.directionMatch}
                      </th>
                      <th className="backtest-table-head-cell">{text.result}</th>
                      <th className="backtest-table-head-cell">{text.status}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {results.map((row) => {
                      const actionLabel = getDecisionActionLabel(row.action, row.actionLabel, null, null, actionLabels);
                      const predictionParts = [actionLabel, row.trendPrediction, row.operationAdvice]
                        .filter((part): part is string => Boolean(part));

                      return (
                        <tr
                          key={row.analysisHistoryId}
                          className="backtest-table-row"
                        >
                          <td className="backtest-table-cell backtest-table-code">
                            <div className="flex flex-col">
                              <span>{row.code}</span>
                              <span className="text-xs text-muted-text">{row.stockName || '--'}</span>
                            </div>
                          </td>
                          <td className="backtest-table-cell text-secondary-text">{row.analysisDate || '--'}</td>
                          <td className="backtest-table-cell text-secondary-text">{phaseLabel(row, language)}</td>
                          <td className="backtest-table-cell max-w-[220px] text-foreground">
                            {predictionParts.length ? (
                              <Tooltip
                                content={predictionParts.join(' / ')}
                                focusable
                              >
                                <div className="flex flex-col gap-1">
                                  <span className="block truncate">{actionLabel || row.trendPrediction || '--'}</span>
                                  {actionLabel && row.trendPrediction && (
                                    <span className="block truncate text-xs text-secondary-text">{row.trendPrediction}</span>
                                  )}
                                  {row.operationAdvice && (
                                    <span className="block truncate text-xs text-secondary-text">{row.operationAdvice}</span>
                                  )}
                                </div>
                              </Tooltip>
                            ) : (
                              '--'
                            )}
                          </td>
                          <td className="backtest-table-cell">
                            <div className="flex items-center gap-2">
                              {actualMovementBadge(row.actualMovement, language)}
                              <span className={
                                row.actualReturnPct != null
                                  ? row.actualReturnPct > 0 ? 'text-success' : row.actualReturnPct < 0 ? 'text-danger' : 'text-secondary-text'
                                  : 'text-muted-text'
                              }>
                                {pct(row.actualReturnPct)}
                              </span>
                            </div>
                          </td>
                          <td className="backtest-table-cell">
                            <span className="flex items-center gap-2">
                              {boolIcon(row.directionCorrect, text)}
                              <span className="text-muted-text">
                                {row.directionExpected ? labelFromMap(row.directionExpected, BACKTEST_DIRECTION_EXPECTED_LABELS[language]) : ''}
                              </span>
                            </span>
                          </td>
                          <td className="backtest-table-cell">{outcomeBadge(row.outcome, language)}</td>
                          <td className="backtest-table-cell">{statusBadge(row.evalStatus, language)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* Pagination */}
              <div className="mt-4">
                <Pagination
                  currentPage={currentPage}
                  totalPages={totalPages}
                  onPageChange={handlePageChange}
                />
              </div>

              <p className="text-xs text-muted-text text-center mt-2">
                {formatUiText(text.totalPage, { total: totalResults, page: currentPage, pages: Math.max(totalPages, 1) })}
              </p>
            </div>
          )}
          <PortfolioBacktestCard language={language} />
        </section>
      </main>
    </div>
  );
};

export default BacktestPage;
