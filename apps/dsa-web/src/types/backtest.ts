/**
 * Backtest API type definitions
 * Mirrors api/v1/schemas/backtest.py
 */
import type { DecisionAction, MarketPhaseSummary } from './analysis';

// ============ Request / Response ============

export type BacktestAnalysisPhase = 'premarket' | 'intraday' | 'postmarket' | 'unknown';
export type BacktestPhaseFilter = BacktestAnalysisPhase | 'all';

export interface BacktestRunRequest {
  code?: string;
  force?: boolean;
  evalWindowDays?: number;
  minAgeDays?: number;
  analysisDateFrom?: string;
  analysisDateTo?: string;
  limit?: number;
}

export interface BacktestRunResponse {
  processed: number;
  saved: number;
  completed: number;
  insufficient: number;
  errors: number;
  appliedEvalWindowDays?: number;
  message?: string | null;
  diagnostics?: Record<string, unknown>;
  // A2: evidence generated for this run.
  runId?: string | null;
  evidenceSha256?: string | null;
  lookaheadStatus?: string | null;
  lookaheadDifferences?: number;
}

export interface BacktestEvidence {
  runId: string;
  createdAt?: string | null;
  evalWindowDays?: number | null;
  engineVersion?: string | null;
  processed?: number | null;
  saved?: number | null;
  completed?: number | null;
  insufficient?: number | null;
  errors?: number | null;
  fingerprints: Record<string, string>;
  dataSnapshot: Record<string, unknown>;
  limitations: string[];
  details: Record<string, unknown>;
}

// ==== B1: executable portfolio backtest ====

export interface PortfolioBacktestRequest {
  code: string;
  startDate: string;
  endDate: string;
  strategy?: string;
  config?: Record<string, unknown>;
}

export interface PortfolioWalkForwardRequest extends PortfolioBacktestRequest {
  trainDays?: number;
  testDays?: number;
  stepDays?: number;
  paramGrid?: Record<string, number[]>;
  objective?: string;
  direction?: 'max' | 'min';
  minTradesOos?: number;
}

export interface PortfolioBacktestTrade {
  tradeDate: string;
  side: string;
  quantity: number;
  price: number;
  fee: number;
  tax: number;
}

export interface PortfolioBacktestResult {
  engine: string;
  code: string;
  able: boolean;
  unableReason?: string | null;
  strategy?: string;
  costProfile?: string | null;
  requestedRange?: string[];
  summary: Record<string, number | null> | null;
  trades: PortfolioBacktestTrade[];
  equityCurve: { date: string; equity: number; cash: number; position: number }[];
  rejectedOrders: { tradeDate: string; side: string; reason: string }[];
  limitations: string[];
  dataQuality?: Record<string, unknown>;
}

// ============ Result Item ============

export interface BacktestResultItem {
  analysisHistoryId: number;
  code: string;
  stockName?: string;
  analysisDate?: string;
  evalWindowDays: number;
  engineVersion: string;
  evalStatus: string;
  evaluatedAt?: string;
  operationAdvice?: string;
  action?: DecisionAction | null;
  actionLabel?: string | null;
  trendPrediction?: string;
  marketPhase?: string | null;
  marketPhaseSummary?: MarketPhaseSummary | null;
  positionRecommendation?: string;
  startPrice?: number;
  endClose?: number;
  maxHigh?: number;
  minLow?: number;
  stockReturnPct?: number;
  actualReturnPct?: number;
  actualMovement?: string;
  directionExpected?: string;
  directionCorrect?: boolean;
  outcome?: string;
  stopLoss?: number;
  takeProfit?: number;
  hitStopLoss?: boolean;
  hitTakeProfit?: boolean;
  firstHit?: string;
  firstHitDate?: string;
  firstHitTradingDays?: number;
  simulatedEntryPrice?: number;
  simulatedExitPrice?: number;
  simulatedExitReason?: string;
  simulatedReturnPct?: number;
}

export interface BacktestResultsResponse {
  total: number;
  page: number;
  limit: number;
  items: BacktestResultItem[];
}

// ============ Performance Metrics ============

export interface PerformanceMetrics {
  scope: string;
  code?: string;
  evalWindowDays: number;
  engineVersion: string;
  computedAt?: string;

  totalEvaluations: number;
  completedCount: number;
  insufficientCount: number;
  longCount: number;
  cashCount: number;
  winCount: number;
  lossCount: number;
  neutralCount: number;

  directionAccuracyPct?: number;
  winRatePct?: number;
  neutralRatePct?: number;
  avgStockReturnPct?: number;
  avgSimulatedReturnPct?: number;

  stopLossTriggerRate?: number;
  takeProfitTriggerRate?: number;
  ambiguousRate?: number;
  avgDaysToFirstHit?: number;

  adviceBreakdown: Record<string, unknown>;
  diagnostics: Record<string, unknown>;

  // A1: additive reliability verdict (never suppresses the metrics above).
  sampleSizeSufficient?: boolean | null;
  metricsReliable?: boolean | null;
  reliabilityNotes?: string[];
}
