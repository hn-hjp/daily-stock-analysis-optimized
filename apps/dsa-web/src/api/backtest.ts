import apiClient from './index';
import { toCamelCase } from './utils';
import type {
  BacktestRunRequest,
  BacktestRunResponse,
  BacktestResultsResponse,
  BacktestResultItem,
  BacktestEvidence,
  PortfolioBacktestRequest,
  PortfolioWalkForwardRequest,
  PortfolioBacktestResult,
  PerformanceMetrics,
  BacktestPhaseFilter,
} from '../types/backtest';

// ============ API ============

export const backtestApi = {
  /**
   * Trigger backtest evaluation
   */
  run: async (params: BacktestRunRequest = {}): Promise<BacktestRunResponse> => {
    const requestData: Record<string, unknown> = {};
    if (params.code?.trim()) requestData.code = params.code.trim();
    if (params.force) requestData.force = params.force;
    if (params.evalWindowDays != null) requestData.eval_window_days = params.evalWindowDays;
    if (params.minAgeDays != null) requestData.min_age_days = params.minAgeDays;
    if (params.analysisDateFrom) requestData.analysis_date_from = params.analysisDateFrom;
    if (params.analysisDateTo) requestData.analysis_date_to = params.analysisDateTo;
    if (params.limit != null) requestData.limit = params.limit;

    const response = await apiClient.post<Record<string, unknown>>(
      '/api/v1/backtest/run',
      requestData,
    );
    return toCamelCase<BacktestRunResponse>(response.data);
  },

  /**
   * Get paginated backtest results
   */
  getResults: async (params: {
    code?: string;
    evalWindowDays?: number;
    analysisDateFrom?: string;
    analysisDateTo?: string;
    analysisPhase?: BacktestPhaseFilter;
    page?: number;
    limit?: number;
  } = {}): Promise<BacktestResultsResponse> => {
    const { code, evalWindowDays, analysisDateFrom, analysisDateTo, analysisPhase, page = 1, limit = 20 } = params;

    const queryParams: Record<string, string | number> = { page, limit };
    if (code) queryParams.code = code;
    if (evalWindowDays) queryParams.eval_window_days = evalWindowDays;
    if (analysisDateFrom) queryParams.analysis_date_from = analysisDateFrom;
    if (analysisDateTo) queryParams.analysis_date_to = analysisDateTo;
    if (analysisPhase && analysisPhase !== 'all') queryParams.analysis_phase = analysisPhase;

    const response = await apiClient.get<Record<string, unknown>>(
      '/api/v1/backtest/results',
      { params: queryParams },
    );

    const data = toCamelCase<BacktestResultsResponse>(response.data);
    return {
      total: data.total,
      page: data.page,
      limit: data.limit,
      items: (data.items || []).map(item => toCamelCase<BacktestResultItem>(item)),
    };
  },

  /**
   * Get overall performance metrics
   */
  getOverallPerformance: async (params: {
    evalWindowDays?: number;
    analysisDateFrom?: string;
    analysisDateTo?: string;
    analysisPhase?: BacktestPhaseFilter;
  } = {}): Promise<PerformanceMetrics | null> => {
    try {
      const queryParams: Record<string, string | number> = {};
      if (params.evalWindowDays) queryParams.eval_window_days = params.evalWindowDays;
      if (params.analysisDateFrom) queryParams.analysis_date_from = params.analysisDateFrom;
      if (params.analysisDateTo) queryParams.analysis_date_to = params.analysisDateTo;
      if (params.analysisPhase && params.analysisPhase !== 'all') queryParams.analysis_phase = params.analysisPhase;
      const response = await apiClient.get<Record<string, unknown>>(
        '/api/v1/backtest/performance',
        { params: queryParams },
      );
      return toCamelCase<PerformanceMetrics>(response.data);
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'response' in err) {
        const axiosErr = err as { response?: { status?: number } };
        if (axiosErr.response?.status === 404) return null;
      }
      throw err;
    }
  },

  /**
   * Get per-stock performance metrics
   */
  getStockPerformance: async (code: string, params: {
    evalWindowDays?: number;
    analysisDateFrom?: string;
    analysisDateTo?: string;
    analysisPhase?: BacktestPhaseFilter;
  } = {}): Promise<PerformanceMetrics | null> => {
    try {
      const queryParams: Record<string, string | number> = {};
      if (params.evalWindowDays) queryParams.eval_window_days = params.evalWindowDays;
      if (params.analysisDateFrom) queryParams.analysis_date_from = params.analysisDateFrom;
      if (params.analysisDateTo) queryParams.analysis_date_to = params.analysisDateTo;
      if (params.analysisPhase && params.analysisPhase !== 'all') queryParams.analysis_phase = params.analysisPhase;
      const response = await apiClient.get<Record<string, unknown>>(
        `/api/v1/backtest/performance/${encodeURIComponent(code)}`,
        { params: queryParams },
      );
      return toCamelCase<PerformanceMetrics>(response.data);
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'response' in err) {
        const axiosErr = err as { response?: { status?: number } };
        if (axiosErr.response?.status === 404) return null;
      }
      throw err;
    }
  },

  /** A2: read-only reproducibility evidence for one run. */
  getEvidence: async (runId: string): Promise<BacktestEvidence> => {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/backtest/runs/${encodeURIComponent(runId)}/evidence`,
    );
    return toCamelCase<BacktestEvidence>(response.data);
  },

  /** B1: executable strategy backtest against the local daily bars (read-only). */
  runPortfolioBacktestFromDb: async (
    params: PortfolioBacktestRequest,
  ): Promise<PortfolioBacktestResult> => {
    const response = await apiClient.post<Record<string, unknown>>(
      '/api/v1/backtest/portfolio/run-from-db',
      {
        code: params.code.trim(),
        start_date: params.startDate,
        end_date: params.endDate,
        strategy: params.strategy || 'buy_and_hold',
        config: params.config || {},
      },
    );
    return toCamelCase<PortfolioBacktestResult>(response.data);
  },

  /** B1 follow-up: rolling IS/OOS validation (read-only). */
  runPortfolioWalkForward: async (
    params: PortfolioWalkForwardRequest,
  ): Promise<Record<string, unknown>> => {
    const response = await apiClient.post<Record<string, unknown>>(
      '/api/v1/backtest/portfolio/walk-forward',
      {
        code: params.code.trim(),
        start_date: params.startDate,
        end_date: params.endDate,
        strategy: params.strategy || 'ma_trend',
        config: params.config || {},
        train_days: params.trainDays,
        test_days: params.testDays,
        step_days: params.stepDays,
        param_grid: params.paramGrid || {},
        objective: params.objective || 'calmar_ratio',
        direction: params.direction,
        min_trades_oos: params.minTradesOos,
      },
    );
    return toCamelCase<Record<string, unknown>>(response.data);
  },

  /** B1 guardian: verify a published baseline without writing it back. */
  verifyPortfolioGuardian: async (
    params: PortfolioBacktestRequest,
  ): Promise<Record<string, unknown>> => {
    const response = await apiClient.post<Record<string, unknown>>(
      '/api/v1/backtest/portfolio/guardian/verify',
      {
        code: params.code.trim(),
        start_date: params.startDate,
        end_date: params.endDate,
        strategy: params.strategy || 'buy_and_hold',
        config: params.config || {},
      },
    );
    return toCamelCase<Record<string, unknown>>(response.data);
  },
};
